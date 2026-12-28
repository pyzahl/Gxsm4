"""copilot_agent/tasks/co_pick.py -- Task 'co_pick': CO pickup scans over area passes and new tiles, AFM test and ...

Moved out of microscope_gradio_agent.py (2026-12-21 restructure)."""
from ..common import latest_session_folder


class CoPickTaskMixin:
    """Task 'co_pick': CO pickup scans over area passes and new tiles, AFM test and re-configuration of a CO tip."""

    # ---- CO pick: scan for a CO pickup with the settings of procedures/co_tip.md (hard limits in code) ----
    def agent_plan_co_pick(self, goal, folder=None):
        """Plan step get_co_tip: one pickup scan on clean ground far from the candidates.

        Bias / current / speed / frame come from the ```co_pick block of co_tip.md (the goal's substrate section wins).
        Hard limits (|bias| 20..400 mV, current <= 50 pA, speed 10..700 A/s) are checked here: out of range -> no plan.
        The ```co_pick_if_no_pickup rules due after the number of scans without a pickup are applied first (ask the
        operator, gap change, apex reconfigure by dip / pulse, AFM test). After the scan the plan comes back here (next
        pickup scan) until the operator ticks 'CO tip on now'; after scans_before_asking scans it asks the operator
        instead. Stores the plan in self._agent_plan; nothing is executed here.

        Instrument: none here; the steps change the scan frame / geometry / gap and start a scan (or the plans of the
        rules dip / pulse the tip or switch to AFM).

        Args:
            goal (str): goal name.
            folder (str | None, optional): scan data folder; None or "" = latest session folder. Defaults to None.

        Returns:
            tuple: (message, plan_md) -- message (str): markdown summary, question to the operator or reason why no plan
            was made; plan_md (str): plan markdown.
        """
        import spm_goals as G
        import spm_scan_policy as SP
        folder = (folder or "").strip() or latest_session_folder()
        P, src = G.co_pick_params(goal)
        bad = SP.check_co_pick(P)
        if bad:
            self._agent_plan = None
            return (f"**CO pick: NOT started -- hard limit violated** ({src}): " + "; ".join(bad) +
                    ". Fix the ```co_pick block in agent/knowledge/procedures/co_tip.md.", self._ag_plan_md())
        cp = G.co_pick_count(goal)
        nmax = int(P.get("scans_before_asking") or 6)
        done = int(cp.get("n") or 0)
        rules, rbad, rsrc = G.co_pick_rules(goal)
        if rbad:
            self._agent_plan = None
            return (f"**CO pick: rules in {rsrc} not understood** -- " + "; ".join(rbad) +
                    ". Fix the ```co_pick_if_no_pickup block.", self._ag_plan_md())
        fired = set(cp.get("fired") or [])
        note = []
        order = sorted(range(len(rules)), key=lambda k: rules[k]["action"] != "ask_operator")   # asking you wins
        for i, r in ((k, rules[k]) for k in order):    # rules due after `done` pickup scans without a CO
            if done <= 0 or (r["when"] == "every" and done % r["n"]) or (r["when"] == "after" and done < r["n"]):
                continue
            key = f"{i}@{done if r['when'] == 'every' else r['n']}"
            if key in fired:
                continue
            bad = SP.check_co_rule(r)
            if bad:
                self._agent_plan = None
                return (f"**CO pick: rule '{r['text']}' violates a hard limit** -- " + "; ".join(bad) + ".",
                        self._ag_plan_md())
            if r["action"] == "ask_operator":
                G.co_pick_mark(goal, key)
                return (f"**CO pick: {done} scans without a pickup -> rule '{r['text']}': your judgement.** Type "
                        "**co on** if it is CO, otherwise steer (advice, tip tune, new area) or **co reset**.",
                        self._ag_plan_md())
            if r["action"] in ("bias", "current"):
                G.co_pick_mark(goal, key, {"bias_mV" if r["action"] == "bias" else "current_pA": r["value"]})
                note.append(f"rule '{r['text']}'")
                continue
            if r["action"] in ("tip_tune", "pulse"):
                G.co_pick_mark(goal, key)
                return self._ag_plan_co_reconfigure(goal, folder, r, done)
            if r["action"] == "afm_test":
                G.co_pick_mark(goal, key)
                msg = self._ag_plan_co_afm_test(goal, folder, r, done)
                if msg:
                    return msg
                note.append(f"rule '{r['text']}' skipped ({self._ag_afm_test_skip})")
                continue
        cp = G.co_pick_count(goal)
        P.update(cp.get("gap") or {})                  # gap changes made by the rules
        bad = SP.check_co_pick(P)
        if bad:
            self._agent_plan = None
            return "**CO pick: NOT started -- hard limit violated:** " + "; ".join(bad), self._ag_plan_md()
        if note:
            src += " + " + ", ".join(note)
        if int(cp.get("n") or 0) >= nmax:
            self._ag_co_ask = True
            return (f"**CO pick: {cp['n']} pickup scans without 'CO tip on'** -- your judgement: tick *CO tip on now* "
                    "if it is CO, or steer ('advice', tip tune, new area); *Steer* 'co reset' starts counting again.",
                    self._ag_plan_md())
        rng = float(P["range_A"])
        area = G.co_pick_area(goal, folder, rng, int(P.get("repeats_per_area") or 1))
        if area.get("error"):
            return f"**CO pick: no clean area found.** {area['error']}", self._ag_plan_md()
        xy = area["xy"]
        pts = int(round(rng / float(P["pixel_A"])))
        bias_V, cur_nA, spd = float(P["bias_mV"]) / 1000.0, float(P["current_pA"]) / 1000.0, float(P["speed_A_s"])
        n = int(cp.get("n") or 0) + 1
        tline = 2 * rng / spd
        steps = [{"title": "Stop scan (if running)", "level": 1, "auto": True, "fn": self._ag_step_stop},
                 {"title": f"Frame centre -> CO area {area['area_no']} pass {area['pass']}/{area['of']} "
                           f"({xy[0]:.0f}, {xy[1]:.0f}) A: {area['why']}",
                  "level": 1, "auto": True, "fn": lambda w=xy, r=rng: self._ag_step_offset(w, r)},
                 {"title": f"Scan geometry {rng:.0f} A, {pts} px ({float(P['pixel_A']):.2f} A/px), {spd:.0f} A/s "
                           f"(~{pts * tline / 60:.0f} min)", "level": 1, "auto": True,
                  "fn": lambda r=rng, p=pts, v=spd: self._ag_step_geometry(r, p, v)},
                 {"title": f"Gap for CO pickup: bias {P['bias_mV']:.0f} mV, current {P['current_pA']:.1f} pA "
                           f"(co_tip.md; limits |20..400| mV, <= 50 pA)", "level": 1, "auto": True,
                  "fn": lambda b=bias_V, c=cur_nA: self._ag_step_co_gap(b, c)},
                 {"title": f"Start CO pickup scan {n}/{nmax} -- watch for a halo on the CO spots, then type 'co on' "
                           "(Steer)", "level": 1, "auto": True,
                  "fn": lambda g=goal: (G.co_pick_scan_started(g), G.co_pick_area_pass(g), self._ag_step_start())[2]}]
        self._agent_plan = {"kind": "co_pick", "goal": goal, "next": 0, "log": [], "target": xy, "steps": steps}
        ahead = "; ".join(area.get("lookahead") or [])
        return (f"**CO pick scan {n}/{nmax}** with {src}: {P['bias_mV']:.0f} mV / {P['current_pA']:.1f} pA, "
                f"{spd:.0f} A/s, {rng:.0f} A frame -- area {area['area_no']}, pass {area['pass']}/{area['of']} "
                f"({area['why']}). Next: {ahead}. The agent marks CO signatures (sharpening, Z/dF step) in every "
                "scan; when the CO spots show a halo type **co on** in *Steer the agent*.",
                self._ag_plan_md())

    def _ag_plan_co_afm_test(self, goal, folder, rule, done):
        """CO pick rule 'afm_test [x Hz]' (operator, 2026-12-11): short constant-height AFM test for a CO tip.

        No clear CO halo for a while and a good tip -> short constant-height AFM test over a homogeneous (non-spotty)
        molecule on clean flat ground; bond contrast = CO tip. Only with base dF at the reference gap better than -x Hz
        and a stable tip. Builds the 'afm' plan (agent_plan) and keeps only the stage (1) Z-adjust window plus a judge
        step (kind "co_afm_test"). The AFM steps are Level 2 (operator clicks).

        Instrument: none here; the plan's steps move the tip and switch to constant-height AFM.

        Args:
            goal (str): goal name.
            folder (str | None): scan data folder.
            rule (dict): parsed rule, keys "text" (str) and optional "df_max_Hz" (float, Hz; default 3.5).
            done (int): pickup scans done without a CO.

        Returns:
            tuple | None: (message, plan_md) (str, str); None when skipped (reason in self._ag_afm_test_skip; the pickup
            scans go on).
        """
        import spm_goals as G
        thr = float(rule.get("df_max_Hz") or 3.5)
        t = (G.load_state(goal).get("tip") or {})
        d = t.get("base_dF_flat_Hz") if t.get("at_ref_gap") else None
        if d is None:
            self._ag_afm_test_skip = "no base dF at the reference gap yet"
            return None
        if d < -thr or t.get("unstable"):
            self._ag_afm_test_skip = (f"tip not good enough: base dF {d:+.2f} Hz (needs better than -{thr:.1f} Hz)"
                                      + (", unstable" if t.get("unstable") else ""))
            return None
        m = G.choose_afm_test_molecule(goal, folder)
        if m.get("error"):
            self._ag_afm_test_skip = m["error"]
            return None
        xy, L = m["xy"], float(m.get("length_A") or 30.0)
        rng = round(min(200.0, max(60.0, 1.6 * L)), 0)
        msg, _ = self.agent_plan("afm", None, range_A=rng, center=xy, goal=goal)
        pl = self._agent_plan or {}
        if pl.get("kind") != "afm":
            return msg, self._ag_plan_md()
        pl["kind"] = "co_afm_test"
        # a test needs only the Z-adjust window over the molecule (stage 1); test/final frames follow with 'co on'
        pl["steps"] = [x for x in pl["steps"] if not x["title"].startswith(("(2)", "(3)"))]
        pl["steps"].append({"title": "Judge the AFM test: bond contrast -> type 'co on'; only blurred/dark -> no CO: "
                                     "'Abort -> STM', then Start / continue plan (back to pickup scans)",
                            "level": 1, "auto": False,
                            "fn": lambda: {"note": "operator judges the AFM test ('co on' or continue pickup)"}})
        G.ledger_add(goal, {"kind": "co_afm_test", "xy": xy, "length_A": L, "scan": m.get("scan"),
                            "base_dF_Hz": d, "rule": rule["text"], "after_scans": done})
        G.discussion_add(goal, "system", f"(agent) CO pick: {done} scans without a clear CO halo, base dF {d:+.2f} Hz "
                                         f"-> AFM test over a homogeneous molecule at ({xy[0]:.0f}, {xy[1]:.0f}) A "
                                         f"(L {L:.0f} A, from {m.get('scan')}; rule '{rule['text']}')")
        return (f"**CO pick: {done} scans without a clear CO halo, tip good ({d:+.2f} Hz) -> rule '{rule['text']}':** "
                f"short constant-height AFM test over a homogeneous molecule at ({xy[0]:.0f}, {xy[1]:.0f}) A, "
                f"{L:.0f} A long, from {m.get('scan')}. AFM steps are Level 2 (your clicks). Bond contrast = CO: type "
                "**co on**.", self._ag_plan_md())

    def _ag_plan_co_reconfigure(self, goal, folder, rule, done):
        """CO pick rule 'tip_tune <d> A at <b> mV' or 'pulse <V> V': reconfigure the apex on clean ground.

        Also when base dF is good; the next pickup scan follows in the same plan. Not a tip-quality episode: the tip
        state is not set to 'tuning'. Dips deeper than the auto limit (7 A) and pulses above |2 V| wait for a click;
        hard limits 20 A / 4 V. Stores the plan (kind "co_reconfigure") in self._agent_plan; nothing is executed here.

        Instrument: none here; the steps change the scan frame, move the tip, load and execute a Z-dip or bias-pulse GVP
        and start the next pickup scan.

        Args:
            goal (str): goal name.
            folder (str | None): scan data folder.
            rule (dict): parsed rule: "text" (str), "action" ("tip_tune" | "pulse"), "depth_A" (float, A) and
                "bias_mV" (float, mV) for a dip, "pulse_V" (float, V) for a pulse.
            done (int): pickup scans done without a CO.

        Returns:
            tuple: (message, plan_md) -- message (str): markdown summary or reason (no clean site, pulse above the
            limit); plan_md (str): plan markdown.
        """
        import spm_goals as G
        import spm_scan_policy as SP
        pulse = rule["action"] == "pulse"
        site = G.choose_dip_site(goal, folder, depth_A=1.0 if pulse else rule["depth_A"])
        if site.get("error"):
            return f"**CO pick -> apex reconfigure: no clean site.** {site['error']}", self._ag_plan_md()
        xy, sp = site["site_xy_A"], site["spacing"]
        self._ag_dip_site = None                       # not a tip-tune episode (no 'tuning' state)
        if pulse:
            V = float(rule["pulse_V"])
            lim = min(SP.CO_PULSE_MAX_V, float(self.safety_limits().get("level1_max_abs_gvp_bias_pulse_du_V", 4.0)))
            if abs(V) > lim:
                return f"**CO pick: pulse {V:+.2f} V above the limit {lim:.1f} V -- not done.**", self._ag_plan_md()
            auto_ok, ramp, what = abs(V) <= SP.CO_PULSE_AUTO_V, 5.0, f"bias pulse {V:+.2f} V"
            load = {"title": f"Load bias-pulse GVP: dU {V:+.2f} V", "level": 1, "auto": True,
                    "fn": lambda v=V: self._load_bias_pulse_unlocked(v)}
            rec = {"kind": "co_reconfigure_pulse", "pulse_V": V}
        else:
            d, bV = float(rule["depth_A"]), float(rule["bias_mV"]) / 1000.0
            auto_ok = d <= G.DIP_RULES["auto_max_A"]
            ramp = float(self.controller_default("gvp_defaults.tip_ramp_time_s", 30.0))
            what = f"Z-dip {d:.0f} A at {bV * 1000:.0f} mV"
            load = {"title": f"Load Z-dip GVP: {d:.0f} A at {bV * 1000:.0f} mV, ramp {ramp:.0f} s", "level": 1,
                    "auto": True, "fn": lambda dd=d, b=bV, r=ramp: self._load_tip_tune_gvp_unlocked(b, dd, r)}
            rec = {"kind": "co_reconfigure_dip", "depth_A": d, "bias_V": bV}

        def _go(r=ramp, g=goal, w=xy):
            """Plan step: execute the loaded dip / pulse GVP and record the apex reconfigure.

            Instrument: executes the loaded GVP (tip dip into the surface or bias pulse); own operation lock.

            Args:
                r (float, optional): GVP ramp time in s. Defaults to the plan's ramp.
                g (str, optional): goal name. Defaults to the plan's goal.
                w (Sequence[float], optional): site (world x, y) in A. Defaults to the plan's site.

            Returns:
                dict: the _ag_step_exec_dip result ({"executed": True, "analysis": ...}, {"error": str} or a guard
                stop).
            """
            out = self._ag_step_exec_dip(r, w, g)
            if out.get("executed"):
                G.ledger_add(g, dict(rec, xy=w, rule=rule["text"], after_scans=done))
                G.discussion_add(g, "system", f"(agent) CO pick: {done} scans without pickup -> apex reconfigure, "
                                              f"{what} at ({w[0]:.0f}, {w[1]:.0f}) A (rule '{rule['text']}')")
            return out
        P = [{"title": "Stop scan (if running)", "level": 1, "auto": True, "fn": self._ag_step_stop},
             {"title": f"Frame centre -> clean site ({xy[0]:.0f}, {xy[1]:.0f}) A ({sp['dist_candidate_A']:.0f} A from "
                       f"candidates; from {site['scan']})", "level": 1, "auto": True,
              "fn": lambda w=xy: self._ag_step_offset(w, 250.0)},
             {"title": "Move tip to the frame centre", "level": 1, "auto": True, "fn": self._ag_step_tip_to_center},
             load,
             {"title": f"EXECUTE {what} -- apex reconfigure for CO pickup"
                       + ("" if auto_ok else "  (above the auto limit: your click)"),
              "level": 1, "auto": "dip" if auto_ok else False, "own_lock": True, "fn": _go},
             {"title": "Next CO pickup scan on this clean area (co_tip.md settings; the mark shows the new apex)",
              "level": 1, "auto": True, "fn": lambda g=goal, w=xy: self._ag_step_co_scan(g, w)}]
        self._agent_plan = {"kind": "co_reconfigure", "steps": P, "next": 0, "log": [], "target": xy,
                            "range_A": 250.0, "goal": goal}
        try:
            st = self._ag_live_state()
            st["fig"], st["fig_new"] = G.dip_site_figure(site), True
        except Exception:
            pass
        return (f"**CO pick: {done} scans without a pickup -> rule '{rule['text']}':** apex reconfigure, {what} on "
                "clean Au (site marked in the scan-watch picture); the next pickup scan follows.", self._ag_plan_md())
