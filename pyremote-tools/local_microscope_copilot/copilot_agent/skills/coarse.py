"""copilot_agent/skills/coarse.py -- Coarse-move skills: retract checks, HV coarse steps, re-approach, site map.

Moved out of microscope_gradio_agent.py (2026-12-21 restructure)."""
import datetime as dt
import os
import time
from ..common import _goal_ok, latest_session_folder


class CoarseSkillMixin:
    """Coarse-move skills: retract checks, HV coarse steps, re-approach, site map."""

    # ---- hyperjump (coarse relocation to pristine area) -- operator procedure, taught step by step ----
    HJ_Z_REF_A = 800.0           # Z-position reference for the safe retract (operator, 2026-12-08)

    HJ_MIN_RISE_A = 1200.0       # it must be at least this far above the current Z, else stop

    HJ_THV_URL = "http://192.168.40.10/"

    HJ_STEPS = 2                 # 'do coarse START -2 2 80.0 1000.0' (operator: usually 2 coarse steps)

    def _ag_step_hj_coarse(self):
        """Hyperjump coarse step: STM guard first, then the XY coarse move (_ag_step_hj_coarse_go).

        Instrument: switches AFM -> STM if needed (forced STM guard, not in dry-run mode), then COARSE MOTOR: XY coarse
        steps on the THV5 controller (see _ag_step_hj_coarse_go).

        Returns:
            dict: the _ag_step_hj_coarse_go result, or the guard's {"stop": str}.
        """
        guard = None if self.runner.dry_run else self._ag_stm_guard("XY coarse move (hyperjump)", force=True)
        if guard and guard.get("stop"):
            return guard
        return self._ag_step_hj_coarse_go()

    def _ag_step_hj_coarse_go(self):
        """Operator's coarse hyperjump (2026-12-08), exactly these THV5 requests.

             (1) coarse?v0=80&p0=1000000&a0=1&c0=0        preset
             (2) coarse?v=80&p0=1000&a0=Y&c0=-N&bs=0      start: direction -2 (= -Y), N steps, 80 V, 1000 us/step
             (3) coarse?v=0&p0=0&a0=Y&c0=0&bs=0           stop
        ONLY with the tip high up (the steps are too fast for the feedback): checks current level > 0, Z at the
        retract reference and no tunnel current before sending anything. The STOP request is always sent after the
        start (also after an error); the move is logged (spm_coarse.log_move, step sum). Then the GXSM offset is set to
        0, 0 for the new site.

        Instrument: COARSE MOTOR -- HTTP requests to the THV5 coarse controller (HJ_THV_URL), N = _hj_steps() XY steps
        along -Y; changes the scan offset to 0, 0. Needs the 'Allow XY coarse motion' switch (self._ag_allow_xy).

        Returns:
            dict: {"requests": list of {"url": str, "status": int}, "offset_0_0": [str, str], "z_after_A": float,
            "next": str}; {"dry_run": True, "urls": list[str]} in dry-run mode; {"stop": str} (nothing sent) when XY
            coarse motion is not allowed or the tip is not safely up.
        """
        import requests
        import spm_scan_watch as W
        if not getattr(self, "_ag_allow_xy", False):
            return {"stop": "XY coarse motion is not allowed: tick 'Allow XY coarse motion (hyperjump)' in the Execute "
                            "panel -- NO coarse request sent"}
        n = self._hj_steps()
        urls = [self.HJ_THV_URL + "coarse?v0=80&p0=1000000&a0=1&c0=0",
                self.HJ_THV_URL + f"coarse?v=80&p0=1000&a0=Y&c0={-n}&bs=0",
                self.HJ_THV_URL + "coarse?v=0&p0=0&a0=Y&c0=0&bs=0"]
        if self.runner.dry_run:
            return {"dry_run": True, "urls": urls}
        z, _ = self._ag_z_now_A()
        lvl = self._ag_get("dsp-fbs-mx0-current-level")
        i_pA = W.read_monitors(W.z_piezo_A_per_V())["i_pA"]
        tgt = getattr(self, "_hj_target", self.HJ_Z_REF_A)
        if not (lvl and lvl > 0) or z < min(tgt, self.HJ_Z_REF_A) - 20 or abs(i_pA) > 2.0:
            return {"stop": f"tip not safely up (Z {z:.0f} A, target {tgt:.0f}, level {lvl}, I {i_pA:.1f} pA) -- "
                            "NO coarse request sent"}
        import spm_coarse as C
        logev = getattr(self.runner.connect(), "logev", None)
        out = []
        try:
            for k, u in enumerate(urls[:2]):
                r = requests.get(u, timeout=3.0)
                out.append({"url": u, "status": r.status_code})
                if k == 1:                               # burst sent: count it (full burst) and log it
                    C.log_move(f"START axis=Y- steps={n} volts=80 period=1000 src=copilot-hyperjump "
                               f"{C.sum_text(C.add_steps('Y', -n))}", logev)
                time.sleep(0.2)
            time.sleep(n * 0.001 + 0.5)                  # N steps at 1000 us each, plus margin
        finally:
            r = requests.get(urls[2], timeout=3.0)       # always STOP, also after an error
            out.append({"url": urls[2], "status": r.status_code})
            C.log_move(f"STOP axis=Y src=copilot-hyperjump {C.sum_text()}", logev)
        # new site starts centred: GXSM offset to 0,0 (tip still high up -- no risk); keep the time up short (creep)
        ox = self.runner.set_parameter("OffsetX", 0.0)
        oy = self.runner.set_parameter("OffsetY", 0.0)
        z2, _ = self._ag_z_now_A()
        return {"requests": out, "offset_0_0": [getattr(ox, "status", "?"), getattr(oy, "status", "?")],
                "z_after_A": round(z2, 1), "next": "re-approach now -- keep the time with Z up minimal (creep)"}

    def _ag_step_hj_reapproach(self):
        """Re-approach after the hyperjump: current level 0 (normal feedback), wait for tunnelling.

        Instrument: changes the current level to 0 (Z feedback brings the tip down to the surface); reads Z and the
        monitors every 2 s for up to 45 s.

        Returns:
            dict: {"tunnelling": True, "z_A": float, "i_pA": float, "z_trace_A": list[float]} plus the _ag_set result;
            {"stop": str, "z_trace_A": list} when Z reaches the end of its range (surface out of fine reach) or does
            not settle within 45 s; {"dry_run": True} in dry-run mode.
        """
        import spm_scan_watch as W
        if self.runner.dry_run:
            return {"dry_run": True}
        r = self._ag_set("dsp-fbs-mx0-current-level", 0.0)
        zav, t0, last, trace = W.z_piezo_A_per_V(), time.time(), None, []
        while time.time() - t0 < 45:
            time.sleep(2.0)
            z, _ = self._ag_z_now_A()
            m = W.read_monitors(zav)
            trace.append(round(z, 1))
            if abs(m["z_V"]) > 0.97 * W.Z_RANGE_V:
                return {"stop": f"Z ran to the end of its range ({m['z_V']:.2f} V): surface out of fine reach -- coarse "
                                "Z approach needed (operator)", "z_trace_A": trace}
            if last is not None and abs(z - last) < 1.0 and m["i_pA"] > 2.0:
                return {"tunnelling": True, "z_A": round(z, 1), "i_pA": round(m["i_pA"], 1), "z_trace_A": trace, **r}
            last = z
        return {"stop": "not settled in tunnelling within 45 s -- check by hand", "z_trace_A": trace}

    def _ag_step_hj_new_site(self, goal):
        """Hyperjump done: start a new site in the goal (map memory fresh) and note it in the discussion.

        Instrument: none (goal state only).

        Args:
            goal (str | None): goal name.

        Returns:
            dict: the _ag_fresh_site result ({"ok": True, "new_site": bool, "msg": str}, {"ok": False, "error": str} or
            {"note": str} without a goal).
        """
        r = self._ag_fresh_site(goal, None, "hyperjump by the agent (XY coarse motion)")
        if r.get("ok"):
            import spm_goals as G
            G.discussion_add(goal, "system", f"(agent) Hyperjump done: {r['msg']}")
        return r

    def _ag_fresh_site(self, goal, start_scan, label, start_t=None):
        """New coarse site = cleared map memory.

        Frames, candidates, hazards of earlier sites no longer count for navigation / targets (kept in the record);
        pending operator targets are left behind; the plan restarts at its first (mapping) step; a pending executor plan
        of the old site is dropped; the first map is at offset 0,0 and a level check follows (new site). Used by the
        agent's hyperjump and by the operator after a manual coarse move. The scan map of the closed site is made in the
        background (_ag_site_map_async).

        Instrument: none (goal state, live state and plan only).

        Args:
            goal (str | None): goal name.
            start_scan (str | None): first scan of the new site (as given by the operator), or None.
            label (str): description of the coarse move for the site record.
            start_t (float | None, optional): site start as Unix time in s (a logged move); None = now, and the old
                site ends at the latest logged XY jump. Defaults to None.

        Returns:
            dict: {"ok": True, "new_site": bool, "msg": str}; {"ok": False, "error": str} when spm_goals.new_site
            refuses; {"note": str} without a goal.
        """
        import spm_goals as G
        if not _goal_ok(goal):
            return {"note": "no goal selected -- mark 'New site' in the Run tab yourself"}
        try:                                                # the old site is closed: its scan map into the data folder
            prev = max([s_.get("start_t") or 0 for s_ in G.load_state(goal).get("sites") or []] or [0])
            if prev:
                t1 = float(start_t) if start_t else time.time()
                if not start_t:                             # manual 'New site': end the old site at the logged jump
                    import spm_coarse as C
                    j = C.latest_xy_jump(prev + 1.0)
                    if j and j["t0"] < t1:
                        t1 = j["t0"]
                self._ag_site_map_async(goal, prev, t1)
        except Exception:
            pass
        ok, msg = G.new_site(goal, start_scan, label, start_t=start_t)
        if not ok:
            return {"ok": False, "error": msg}
        st = G.load_state(goal)
        for tg in st.get("operator_targets") or []:
            if tg["status"] == "pending":
                tg["status"] = "left behind (hyperjump)"
        pb = st.setdefault("playbook", {})
        first = (G.load_playbook(goal)[0] or {}).get("steps") or [{}]
        pb.update(step=first[0].get("id"), candidate=None)
        pb.pop("force_survey", None)
        pb.pop("zoomed", None)
        st.pop("operator_afm", None)
        # the tip state is NOT touched: a coarse move does not change the apex (a landing incident shows up in the
        # measured hints of the next scans). A pending tune re-measure is judged by the next reference-gap scan here.
        st["tip_check_pending"] = False
        G.save_state(goal, st)
        pl = getattr(self, "_agent_plan", None)
        if pl and pl.get("kind") != "hyperjump":
            self._agent_plan = None                         # targets of the old site are meaningless now
        lst = self._ag_live_state()
        lst.update(live_ids=[], hazards=set())
        self._ag_goal_cache = None
        return {"ok": True, "new_site": ok, "msg": msg}

    def _ag_site_map_async(self, goal, t0, t1):
        """Background: outline map of all scan frames of the closed site [t0, t1).

        With the candidates / operator targets found there -> <data folder>/SiteMap-<first>-<last>.png (spm_site_map);
        ledger 'site_map' + discussion note. Reads scan headers only (no PySHM, no instrument access). Runs in a daemon
        thread "site-map".

        Args:
            goal (str): goal name.
            t0 (float): site start as Unix time in s.
            t1 (float): site end as Unix time in s.

        Returns:
            None.
        """
        import threading
        folder = getattr(self, "_ag_folder", None) or latest_session_folder()
        if not folder or not os.path.isdir(folder):
            return

        def _go():
            """Thread body: read the scans of [t0, t1), draw the site map, record it in ledger and discussion.

            Errors are recorded as a "site_map" ledger entry with "error".

            Returns:
                None.
            """
            import spm_goals as G
            import spm_site_map as M
            try:
                scans = M.read_scans(folder, t0=t0, t1=t1)
                if not scans:
                    return
                starts = []                                 # agent-started scans: 'Start scan' steps of the ledger
                for e in G.ledger(goal):
                    if e.get("kind") == "agent_step" and e.get("step") == "Start scan" and e.get("ok"):
                        try:
                            starts.append(dt.datetime.fromisoformat(e["logged"]).timestamp())
                        except Exception:
                            pass
                agent = {n for t, n, *_ in scans if any(0 <= t - s_ < 120 for s_ in starts)}
                n0, n1 = scans[0][1], scans[-1][1]
                out = os.path.join(folder, f"SiteMap-{n0:03d}-{n1:03d}.png")
                frames = M.make_map(scans, out, agent, features=M.goal_features(goal, t0, t1))
                G.ledger_add(goal, {"kind": "site_map", "png": out, "scans": [n0, n1], "n_scans": len(scans),
                                    "n_frames": len(frames), "t0": t0, "t1": t1})
                G.discussion_add(goal, "system", f"(site closed) scan map of the old site saved: {out} "
                                                 f"({len(scans)} scans {n0}-{n1}, {len(frames)} frames)")
            except Exception as e:
                try:
                    G.ledger_add(goal, {"kind": "site_map", "error": str(e)[:200], "t0": t0, "t1": t1})
                except Exception:
                    pass

        threading.Thread(target=_go, daemon=True, name="site-map").start()

    COARSE_POLL_S = 20.0

    def _ag_coarse_watch(self, goal):
        """Detect a logged XY coarse move after the current site start and start a new site from it.

        Logged XY coarse move (HVC tool or another source, 'CoarseMove' lines in the gxsm event log, since 2026-12-13)
        after the current site start -> new site from the move time, automatically. Z-only moves (approach / retract)
        keep the site. The agent's own hyperjump sets its site itself. Polled at most every COARSE_POLL_S s.

        Instrument: none (reads the event log via spm_coarse; goal state).

        Args:
            goal (str | None): goal name.

        Returns:
            str | None: markdown message when a move was seen (or the watch failed); None otherwise.
        """
        import spm_coarse as C
        import spm_goals as G
        if not _goal_ok(goal) or time.time() - getattr(self, "_ag_coarse_t", 0) < self.COARSE_POLL_S:
            return None
        self._ag_coarse_t = time.time()
        pl = getattr(self, "_agent_plan", None)
        if pl and pl.get("kind") == "hyperjump":
            return None
        try:
            sites = G.load_state(goal).get("sites") or []
            last = max([s_.get("start_t") or 0 for s_ in sites] or [0])
            j = C.latest_xy_jump(last + 1.0)
        except Exception as e:
            return f"coarse watch: {str(e)[:100]}"
        if not j:
            return None
        what = C.describe(j)
        r = self._ag_fresh_site(goal, None, f"{what} (logged)", start_t=j["t0"])
        if not r.get("ok"):
            return f"coarse move seen, new site NOT set: {r.get('error') or r.get('note')}"
        G.discussion_add(goal, "system", f"(coarse move, from the log) {r['msg']}: {what} -- map memory cleared, "
                                         "plan restarts with mapping")
        return (f"**Coarse move detected ({what}) -> new site from {time.strftime('%H:%M:%S', time.localtime(j['t0']))}.** "
                "Map memory cleared; the plan restarts with mapping (offset 0,0 first).")

    def _ag_step_hj_check(self):
        """Hyperjump check: target Z reference = max(HJ_Z_REF_A, Z + HJ_MIN_RISE_A), inside the Z range.

        Stores the target in self._hj_target for the next steps.

        Instrument: reads only (Z, Z range).

        Returns:
            dict: {"z_now_A": float, "z_ref_target_A": float, "z_range_A": float} (A) and "stop" (str) when the target
            is above 97 % of the Z range; {"dry_run": True} in dry-run mode.
        """
        if self.runner.dry_run:
            return {"dry_run": True}
        z, zmax = self._ag_z_now_A()
        target = max(self.HJ_Z_REF_A, z + self.HJ_MIN_RISE_A)        # operator rule: +800 A, or more if Z+1200 > 800
        self._hj_target = target
        out = {"z_now_A": round(z, 1), "z_ref_target_A": round(target, 1), "z_range_A": round(zmax or 0, 1)}
        if zmax and target > 0.97 * zmax:
            out["stop"] = (f"target {target:.0f} A (Z {z:.0f} A + {self.HJ_MIN_RISE_A:.0f}) is outside the Z range "
                           f"(+-{zmax:.0f} A) -- stop for now (needs: Z reference all up + a coarse Z step up first)")
        return out

    def _ag_step_hj_current_level(self):
        """Hyperjump: current level = current setpoint (set_current_level_zcontrol).

        Current-limited constant height, so that the Z reference set next pulls the tip up.

        Instrument: changes the current level (dsp-fbs-mx0-current-level, nA) to the current setpoint.

        Returns:
            dict: the _ag_set result; {"dry_run": True} in dry-run mode.
        """
        if self.runner.dry_run:
            return {"dry_run": True}
        cs = self._ag_get("dsp-fbs-mx0-current-set")
        return self._ag_set("dsp-fbs-mx0-current-level", cs)

    def _ag_step_hj_verify_up(self):
        """Hyperjump: verify that Z rose to within 20 A of the target reference within 30 s.

        Instrument: reads only (Z, once per s).

        Returns:
            dict: {"z_A": float, "ok": "tip retracted"}; {"stop": str} when Z stays low; {"dry_run": True} in dry-run
            mode.
        """
        if self.runner.dry_run:
            return {"dry_run": True}
        t0, z = time.time(), None
        tgt = getattr(self, "_hj_target", self.HJ_Z_REF_A)
        while time.time() - t0 < 30:
            z, _ = self._ag_z_now_A()
            if z >= tgt - 20:
                return {"z_A": round(z, 1), "ok": "tip retracted"}
            time.sleep(1.0)
        return {"stop": f"Z only at {z:.0f} A after 30 s (reference {tgt:.0f} A) -- check before any coarse move"}
