"""copilot_agent/handover.py -- who has the instrument: operator takeover, hand-back and the session end.

Added 2026-12-27 (package P1 of docs/copilot_plan_hr_afm_2026-12-27.md). Before every automatic step the agent asks:
did somebody else start or stop a scan, or change a setting the agent had set? Then the plan pauses and nothing is sent
until the operator hands back (Start / continue plan, Execute next step, 'seq resume', a new sequence).

The pause is a latch of its own (self._ag_takeover): the Arm / Auto checkboxes cannot carry it, because the GUI timer
writes their browser state back to the backend every 2 s.

Own actions are recorded by own_actions.OwnActions, which wraps startscan / stopscan / set of the runner's GXSM connection, so every
code path of the copilot is covered. Scan starts and stops are read from the gxsm event log (~/Ev_*.log), not PySHM."""
import glob
import math
import os
import threading
import time

from own_actions import OwnActions, WATCHED_SETTINGS

from .constants import AFM_DETECT_BIAS_V

# own call -> log line: measured 2026-12-27 on 366 ledger steps, the StartScan line follows the call within ~1 s; a stop
# is logged when the scan has really ended (slow AFM lines), so it gets more time
OWN_START_WINDOW_S = 20.0
OWN_STOP_WINDOW_S = 30.0
OWN_CLOCK_SLACK_S = 2.0             # the log has 1 s resolution
START_GLITCH_S = 6.0                # an own scan that ends this soon ended by itself (2026-12-16 start glitch)
REPEAT_GAP_S = 3.0                  # GXSM 'Repeat' starts the next frame 0-2 s after a normal end (81 of 81 in 12/2026)
LOG_TAIL_BYTES = 60000
DIP_POSITION_TOL_A = 5.0            # dip only if the tip is this close to the planned site
SESSION_NO_DIP_S = 300.0            # no dip / pulse in the last minutes before the session end


def read_scan_events(path=None):
    """Scan starts and ends from the end of the gxsm event log.

    Args:
        path (str | None, optional): log file; None = the newest ~/Ev_*.log. Defaults to None.

    Returns:
        list[tuple[float, str]]: (epoch s, "start" | "end" | "interrupted") in log order; [] if not readable.
    """
    try:
        p = path or max(glob.glob(os.path.expanduser("~/Ev_*.log")), key=os.path.getmtime)
        with open(p, "rb") as f:
            f.seek(max(0, os.path.getsize(p) - LOG_TAIL_BYTES))
            lines = f.read().decode("utf-8", "replace").splitlines()
    except (OSError, ValueError):
        return []
    out = []
    for ln in lines:
        kind = "start" if "*StartScan" in ln else \
            ("interrupted" if "interrupted" in ln else "end") if "*EndOfScan" in ln else None
        if kind:
            try:
                out.append((time.mktime(time.strptime(ln[:24], "%a %b %d %H:%M:%S %Y")), kind))
            except ValueError:
                pass
    return out


def label_scan_events(events, starts, stops):
    """Decide for every scan start / interruption whether the copilot caused it (each own call explains one event).

    Args:
        events (list[tuple[float, str]]): read_scan_events().
        starts (Iterable[float]): epoch s of the copilot's own startscan calls.
        stops (Iterable[float]): epoch s of its own stopscan calls.

    Returns:
        list[tuple[float, str, bool]]: (t, kind, own); kind "repeat" = GXSM's own next frame (Repeat on), nobody's
        action; its own flag is that of the frame before.
    """
    starts, stops, out, last_start, last_end = sorted(starts), sorted(stops), [], None, None

    def take(calls, t, window):
        """Use up the first own call that explains an event logged at t.

        Args:
            calls (list[float]): epoch s of own calls, sorted; the call used is removed.
            t (float): epoch s of the event.
            window (float): longest time from the call to its event (s).

        Returns:
            bool: True if an own call explains the event.
        """
        for c in calls:
            if -OWN_CLOCK_SLACK_S <= t - c <= window:
                calls.remove(c)
                return True
        return False
    for t, kind in events:
        if kind == "start":
            own = take(starts, t, OWN_START_WINDOW_S)
            if not own and last_end is not None and t - last_end <= REPEAT_GAP_S:
                kind, own = "repeat", bool(last_start and last_start[1])
            last_start = (t, own)
        elif kind == "interrupted":
            own = take(stops, t, OWN_STOP_WINDOW_S) or \
                bool(last_start and last_start[1] and t - last_start[0] <= START_GLITCH_S)
        else:
            own = bool(last_start and last_start[1])
        last_end = t if kind == "end" else None
        out.append((t, kind, own))
    return out


def parse_session_end(text, now=None):
    """'HH:MM' -> epoch s of the next such time.

    Args:
        text (str | None): clock time; empty = no session end.
        now (float | None, optional): current epoch s. Defaults to None (time.time()).

    Returns:
        float | None: epoch s, or None for empty text.

    Raises:
        ValueError: if the text is not HH:MM.
    """
    text = (text or "").strip()
    if not text:
        return None
    now = time.time() if now is None else now
    hm = time.strptime(text, "%H:%M")
    lt = time.localtime(now)

    def at(day):
        """Epoch s of HH:MM on a day (mktime handles month ends and daylight saving).

        Args:
            day (int): days from today.

        Returns:
            float: epoch s.
        """
        return time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday + day, hm.tm_hour, hm.tm_min, 0, 0, 0, -1))
    return at(0) if at(0) > now else at(1)


class HandoverMixin:
    """Operator takeover latch, hand-back, dip position check and session end."""

    # ---- takeover ----
    def _ag_own(self):
        """The runner's record of own actions (created on first use for stand-in runners).

        Returns:
            OwnActions: the record.
        """
        own = getattr(self.runner, "own_actions", None)
        if own is None:
            own = self.runner.own_actions = OwnActions()
        return own

    def _ag_handback(self):
        """The operator gives the instrument to the agent: clear the latch, accept the present state as it is.

        Returns:
            None.
        """
        self._ag_takeover = None
        self._ag_handback_t = time.time()
        self._ag_own().settings.clear()

    def _ag_foreign_scan_event(self):
        """The first scan start or interruption since the last hand-back that the copilot did not cause.

        Returns:
            str | None: reason text, or None.
        """
        t0 = getattr(self, "_ag_handback_t", None)
        if t0 is None:                                  # no hand-back yet since the GUI start: count from now on
            self._ag_handback_t = time.time()
            return None
        own = self._ag_own()
        for t, kind, mine in label_scan_events(read_scan_events(), own.starts, own.stops):
            if t > t0 and not mine and kind in ("start", "interrupted"):
                return (f"a scan was {'started' if kind == 'start' else 'stopped'} at "
                        f"{time.strftime('%H:%M:%S', time.localtime(t))}, not by the agent")
        return None

    def _ag_foreign_setting(self):
        """A watched setting that no longer has the value the agent wrote last.

        Instrument: reads only (one gxsm.get per setting the agent has set since the hand-back).

        Returns:
            str | None: reason text, or None (all as set, nothing set yet, or not readable).
        """
        for ref, want in list(self._ag_own().settings.items()):
            label, tol, rel = WATCHED_SETTINGS[ref]
            try:
                have = float(self._ag_get(ref))
            except Exception:
                continue
            if abs(have - want) > max(tol, rel * abs(want)):
                return f"{label} is {have:.5g}, the agent had set {want:.5g}"
        return None

    def _ag_check_takeover(self, settings=False):
        """Check for operator action and latch the pause.

        Args:
            settings (bool, optional): also compare the settings (reads PySHM). Defaults to False (log file only).

        Returns:
            str | None: why the agent is paused, or None (the agent may act).
        """
        tk = getattr(self, "_ag_takeover", None)
        if tk or self.runner.dry_run:
            return tk["why"] if tk else None
        why = self._ag_foreign_scan_event() or (self._ag_foreign_setting() if settings else None)
        if why:
            self._ag_latch(why)
        return why

    def _ag_takeover_tick(self, driving):
        """Watch-timer check: latch the pause as soon as the operator acts while the agent drives.

        A sequence that asked for a running scan ('level') takes the operator's scan start as the answer, not as a
        takeover.

        Args:
            driving (bool): the agent may act by itself (Arm and auto-confirm on, or a sequence is active).

        Returns:
            str | None: message when the pause was latched just now, else None.
        """
        if not driving or getattr(self, "_ag_takeover", None):
            return None
        sq = getattr(self, "_ag_seq", None) or {}
        if "needs a running scan" in str(sq.get("waiting") or ""):
            self._ag_handback()
            return None
        why = self._ag_check_takeover()
        return self._ag_takeover_md(why) if why else None

    def _ag_latch(self, why):
        """Pause the agent: no step runs, no continuation, auto Z and AFM hold off. Sends nothing to the microscope.

        Args:
            why (str): reason shown to the operator.

        Returns:
            None.
        """
        self._ag_takeover = {"why": why, "t": time.time()}
        for name in ("_ag_autoz", "_ag_hold"):
            d = getattr(self, name, None) or {}
            if d.get("on"):
                d["on"] = False
        self._ag_job_off()
        st = self._ag_live_state()
        st["user_stopped"], st["finished_t"] = time.time(), None
        self._ag_ledger({"kind": "operator_pause", "why": why,
                         "plan": (getattr(self, "_agent_plan", None) or {}).get("kind")})

    @staticmethod
    def _ag_takeover_md(why):
        """Message for a latched pause.

        Args:
            why (str): reason.

        Returns:
            str: Markdown.
        """
        return (f"**PAUSED -- you have control:** {why}. The agent sends nothing. Press *Start / continue plan* to "
                "hand back (a sequence: `seq resume`).")

    def agent_exec_click(self, arm, auto):
        """'Execute next step' button: the click is the operator's consent, so it also hands back.

        Args:
            arm (bool): "Arm agent actions" checkbox.
            auto (bool): "Auto-confirm Level-1 steps" checkbox.

        Returns:
            tuple: agent_exec_next() outputs.
        """
        self._ag_handback()
        return self.agent_exec_next(arm, auto)

    # ---- dip position ----
    def _ag_dip_position_check(self, xy, goal=None):
        """Last check before a dip or pulse: is the tip really at the planned site, and is the site still allowed?

        Refuses when anything cannot be read.

        Instrument: reads only (scan status, scan settings, live tip position).

        Args:
            xy (Sequence[float] | None): planned site (world x, y) in A.
            goal (str | None, optional): goal whose candidates and earlier dips are kept clear. Defaults to None.

        Returns:
            dict: {"tip_xy_A": [x, y], "off_A": float}; or {"stop": str}.
        """
        from microscope_coordinates import ScanGeometry
        if xy is None:
            return {"stop": "no dip: no planned site given"}
        try:
            busy = self.scan_is_busy_report()
            if busy.get("busy"):
                return {"stop": "no dip: scan/GVP still busy: " + str(busy.get("reason", ""))}
            geo = ScanGeometry.from_settings(self.runner._scan_settings(None))
            self.runner.get_live_tip_position_monitor()
            m = self.runner.data["live_tip_position"]
            tip = geo.local_to_world(float(m["dsp-GVP-XS-MONITOR"]), float(m["dsp-GVP-YS-MONITOR"]))
            tx, ty = float(tip.x_A), float(tip.y_A)
            off = math.hypot(tx - float(xy[0]), ty - float(xy[1]))
        except Exception as e:
            return {"stop": f"no dip: tip position not readable ({str(e)[:120]})"}
        if not off <= DIP_POSITION_TOL_A:                       # also catches NaN
            return {"stop": f"no dip: the tip is at ({tx:.0f}, {ty:.0f}) A, {off:.0f} A from the planned site "
                            f"({float(xy[0]):.0f}, {float(xy[1]):.0f}) A -- plan again"}
        if goal:
            try:
                near = self._ag_dip_site_conflict((tx, ty), goal)
            except Exception as e:
                near = f"spacing rules not checkable ({str(e)[:120]})"
            if near:
                return {"stop": "no dip: " + near}
        return {"tip_xy_A": [round(tx, 1), round(ty, 1)], "off_A": round(off, 1)}

    @staticmethod
    def _ag_dip_site_conflict(tip, goal):
        """Spacing rules (spm_goals.DIP_RULES) at the real tip position, with today's candidates and dips.

        Args:
            tip (tuple[float, float]): tip position (world x, y) in A.
            goal (str): goal name.

        Returns:
            str | None: what is too close, or None.
        """
        import spm_goals as G
        import spm_navigation as N
        R, tol = G.DIP_RULES, DIP_POSITION_TOL_A                # the planned site kept the full distance
        cands = [c["xy"] for c in G.assess(goal)["candidates"] if c.get("this_site", True)]
        t0 = N.site_start(G.load_state(goal))
        dips = [r["xy"] for r in G.ledger(goal) if r.get("kind") in ("tip_tune_dip", "co_reconfigure_dip")
                and r.get("xy") and ledger_time(r) >= t0]
        for what, pts, dmin in (("a candidate", cands, R["min_from_candidates_A"]),
                                ("an earlier dip", dips, R["min_from_dips_A"])):
            d = min([math.hypot(tip[0] - p[0], tip[1] - p[1]) for p in pts] or [1e9])
            if d < dmin - tol:
                return f"{what} is {d:.0f} A from the tip (rule: {dmin:.0f} A) -- plan again"
        return None

    # ---- session end ----
    def agent_set_session_end(self, text):
        """GUI field 'Session end': from then on the agent starts nothing; its own scan stops and it returns to STM.

        Runs in a small background thread, so it also works with the browser closed.

        Args:
            text (str): "HH:MM", or empty to switch it off.

        Returns:
            str: Markdown status.
        """
        try:
            t = parse_session_end(text)
        except ValueError:
            return f"**Session end '{text}' not understood** -- use HH:MM (24 h). Unchanged."
        self._ag_session_end_t = t
        if t is None:
            return "Session end off."
        th = getattr(self, "_ag_session_thread", None)
        if th is None or not th.is_alive():
            th = self._ag_session_thread = threading.Thread(target=self._ag_session_loop, daemon=True,
                                                            name="agent-session-end")
            th.start()
        return (f"**Session end {time.strftime('%a %H:%M', time.localtime(t))}:** then the agent stops its own scan, "
                "returns to STM and pauses. Your own scans are left alone.")

    def _ag_session_loop(self):
        """Background thread: wait for the session end, act once, finish. Ends too when the field is cleared."""
        while True:
            t = getattr(self, "_ag_session_end_t", None)
            if t is None:
                return
            if time.time() >= t:
                try:                                    # the time stays set until done: it blocks new steps meanwhile
                    self._ag_session_end()
                except Exception as e:
                    self._ag_live_state()["msg"] = f"session end failed: {str(e)[:150]}"
                    self._ag_latch(f"session end reached, but the return to STM failed: {str(e)[:120]}")
                if self._ag_session_end_t == t:         # not changed meanwhile
                    self._ag_session_end_t = None
                    return
            time.sleep(min(5.0, max(0.2, t - time.time())))

    def _ag_session_end(self):
        """The session end is reached: stop the agent's own scan / leave the agent's own AFM mode, then pause.

        Instrument: safe retract to STM (agent_abort_to_stm) only if the running scan or the AFM mode is the agent's
        own and the operator has not taken over; otherwise nothing is sent.

        Returns:
            str: what was done.
        """
        taken = self._ag_check_takeover(settings=True)
        own = self._ag_own()
        ev = label_scan_events(read_scan_events(), own.starts, own.stops)
        own_scan = bool(ev and ev[-1][1] in ("start", "repeat") and ev[-1][2])
        own_afm = False
        if not self.runner.dry_run and not taken and own.last_bias_V is not None and \
                abs(own.last_bias_V) < AFM_DETECT_BIAS_V:
            own_afm = abs(float(self._ag_get("dsp-fbs-bias")) - own.last_bias_V) < 0.0005
        if self.runner.dry_run:
            what = "dry run, nothing sent"
        elif taken:
            what = "you have control, nothing sent"
        elif own_scan or own_afm:
            what = "agent scan / AFM mode ended: " + str(self.agent_abort_to_stm(True)[0])[:200]
        else:
            what = "no agent scan running, nothing sent"
        self._ag_latch(f"session end reached ({what})")
        self._ag_live_state()["msg"] = f"Session end: {what}"
        return what

    def _ag_session_block(self, step):
        """Whether the session end forbids starting this step.

        Args:
            step (dict): plan step ("own_lock" marks dips and pulses).

        Returns:
            str | None: reason, or None.
        """
        t = getattr(self, "_ag_session_end_t", None)
        if t is None:
            return None
        left = t - time.time()
        if left <= 0:
            return "session end reached"
        if step.get("own_lock") and left < SESSION_NO_DIP_S:
            return f"session ends in {left / 60:.0f} min: no dip or pulse any more"
        return None


def ledger_time(rec):
    """Epoch s of a goal ledger record.

    Args:
        rec (dict): record with "t" (epoch s) or "logged" ("YYYY-MM-DDTHH:MM:SS").

    Returns:
        float: epoch s (now if it has no readable time, so the record is never skipped as too old).
    """
    try:
        return float(rec["t"]) if rec.get("t") else time.mktime(time.strptime(rec["logged"][:19], "%Y-%m-%dT%H:%M:%S"))
    except (KeyError, TypeError, ValueError):
        return time.time()
