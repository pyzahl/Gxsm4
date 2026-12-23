"""Auto Approach tab: the operator's deterministic coarse Z auto approach (autoapp-hv5.py) as a background job
with Start / Stop, progress and a live Z / dFrequency watch.

Procedure, exactly as the operator's script (2026-12-10):
  loop:
    check range: current setpoint I -> feedback extends the tip; poll every 0.5 s while VZ < +100 V,
                 for up to the check time.  VZ still < +100 V at the end -> surface in range: DONE (tip tunnelling).
                 VZ reaches +100 V (full extension, no current) -> not in range.
    stop if |dF| >= dF limit (tip too close / force interaction) or the user/GXSM aborts (script-control 0).
    retract:     current setpoint 0 -> wait until VZ <= -100 V (fully retracted).
    coarse:      THV5 Z burst of N steps down:  coarse?v0=V&p0=P&a0=Z&c0=0  then  coarse?v=V&p0=P&a0=Z&c0=-N&bs=0
    wait 0.5 s; if |dF| > limit wait 1.5 s more.
VZ = -rtquery('z')[0]  (Z HV volts, watchdog sign), dF = rtquery('f')[0] (Hz).

NOTE: Level3ProtectedController.check_range/run_auto_approach in microscope_actions.py is NOT used: its
'reached' test is inverted relative to this script (it stops at full extension and steps further down when the
surface is in range).
"""
import collections
import datetime as dt
import json
import threading
import time
from pathlib import Path

LOG_DIR = Path(__file__).resolve().parent / "logs"

APPROACH_DEFAULTS = {
    "current_nA": 0.013,     # check-range current setpoint
    "steps": 3,              # coarse steps per cycle
    "voltage_V": 50,         # THV5 coarse step voltage
    "period_us": 1000,       # THV5 step period p0 (script: int(1000*1.0))
    "check_s": 30.0,         # check-range time per cycle
    "df_limit_Hz": 5.0,      # stop when |dF| reaches this
    "max_steps": 3000,       # safety cap on total coarse steps per run
}
VZ_FULL_EXT_V = 100.0        # VZ >= this: tip fully extended (no surface in range)
PLOT_WINDOW_S = 120.0        # approach plot: show only the last 120 s (scrolls; the full trace stays in memory)
VZ_RETRACTED_V = -100.0      # VZ <= this: fully retracted
RETRACT_TIMEOUT_S = 60.0     # no coarse step if the retract does not complete in this time
POLL_S = 0.5


class ApproachGuiMixin:
    """needs: self.runner (MicroscopeActionRunner), self.control_level, self.config / controller_default"""

    def _ap_state(self):
        """Return the auto-approach state dict, creating it on first use.

        Returns:
            dict: shared job state with keys "running" (bool), "phase" (str), "cycle" (int), "steps" (int, total
            coarse steps), "t0" (float | None, epoch s), "vz" (float | None, Z HV V), "df" (float | None, Hz),
            "msg" (str), "result" (str | None), "params" (dict | None), "trace" (deque of (t, vz, df)),
            "marks" (deque of (t, total steps)), "log" (deque of str), "stop" (threading.Event),
            "thread" (threading.Thread | None), "ver"/"drawn_ver" (int, redraw counters) and later "fig".
        """
        st = getattr(self, "_ap", None)
        if st is None:
            st = self._ap = {"running": False, "phase": "idle", "cycle": 0, "steps": 0, "t0": None,
                             "vz": None, "df": None, "msg": "Not started.", "result": None, "params": None,
                             "trace": collections.deque(maxlen=7200),      # (t, vz, df) ~1 h at 0.5 s
                             "marks": collections.deque(maxlen=2000),      # (t, total steps) coarse bursts
                             "log": collections.deque(maxlen=300), "stop": threading.Event(),
                             "thread": None, "ver": 0, "drawn_ver": -1}
        return st

    def _ap_thv_url(self):
        """Return the THV5 coarse controller base URL.

        Returns:
            str: base URL ending with "/" (controller default "level3_thv_base_url", else config
            "thv_base_url", else "http://192.168.40.10/").
        """
        try:
            u = self.controller_default("level3_thv_base_url", self.config.get("thv_base_url", "http://192.168.40.10/"))
        except Exception:
            u = "http://192.168.40.10/"
        return str(u).rstrip("/") + "/"

    # ---------- logging ----------
    def _ap_log(self, text, gxsm_log=False, **rec):
        """Append a message to the approach log, the JSONL file and optionally the GXSM event log.

        Args:
            text (str): log message; also becomes the current status message.
            gxsm_log (bool, optional): also write "CoPilot AutoApproach: <text>" to the GXSM event log
                (skipped in dry run). Defaults to False.
            **rec: extra JSON-serialisable fields written to logs/auto_approach.jsonl.

        Returns:
            None.
        """
        st = self._ap_state()
        line = f"{dt.datetime.now():%H:%M:%S} {text}"
        st["log"].append(line)
        st["msg"] = text
        st["ver"] += 1
        try:
            LOG_DIR.mkdir(exist_ok=True)
            with open(LOG_DIR / "auto_approach.jsonl", "a", encoding="utf-8") as f:
                f.write(json.dumps({"t": dt.datetime.now().isoformat(timespec="seconds"), "msg": text, **rec}) + "\n")
        except Exception:
            pass
        if gxsm_log and not self.runner.dry_run:
            try:
                self.runner.connect().logev("CoPilot AutoApproach: " + text)
            except Exception:
                pass

    # ---------- readings (one rtquery each, PySHM calls are locked/paced in gxsm4process) ----------
    def _ap_read(self):
        """Read Z HV and dF once and record them in the trace.

        Returns:
            tuple: (vz, df) -- vz (float): Z HV voltage in V (-rtquery('z')[0], +100 V = fully extended);
            df (float): frequency shift in Hz (rtquery('f')[0]).
        """
        g = self.runner.connect()
        vz = -float(g.rtquery("z")[0])
        df = float(g.rtquery("f")[0])
        st = self._ap_state()
        st["vz"], st["df"] = vz, df
        st["trace"].append((time.time(), vz, df))
        st["ver"] += 1
        return vz, df

    def _ap_user_ok(self):
        """Check whether the approach may continue.

        Returns:
            bool: False if Stop was pressed, GXSM "script-control" is <= 0 or cannot be read; else True.
        """
        st = self._ap_state()
        if st["stop"].is_set():
            return False
        try:
            return int(float(self.runner.connect().get("script-control"))) > 0
        except Exception:
            return False

    def _ap_set_current(self, nA):
        """Write the feedback current setpoint.

        Args:
            nA (float): current setpoint in nA (0 retracts the tip).

        Returns:
            None.
        """
        self.runner.connect().set("dsp-fbs-mx0-current-set", "{}".format(nA))

    def _ap_sleep(self, s):
        """sleep, but wake up immediately on Stop

        Args:
            s (float): sleep time in s.

        Returns:
            None.
        """
        self._ap_state()["stop"].wait(s)

    # ---------- THV5 ----------
    def _ap_thv(self, path):
        """Send one GET request to the THV5 coarse controller.

        Args:
            path (str): request path relative to the THV5 base URL, e.g. "coarse?v=0&p0=0&a0=Z&c0=0&bs=0".

        Returns:
            int: HTTP status code.

        Raises:
            requests.RequestException: on connection errors or timeout (3 s).
        """
        import requests
        r = requests.get(self._ap_thv_url() + path, timeout=3.0)
        return r.status_code

    def _ap_thv_stop(self):
        """Send the THV5 Z stop request.

        Returns:
            int | str: HTTP status code, or an error text if the request failed.
        """
        try:
            return self._ap_thv("coarse?v=0&p0=0&a0=Z&c0=0&bs=0")
        except Exception as e:
            return f"stop request failed: {e}"

    # ---------- procedure steps ----------
    def _ap_check_range(self, I_nA, to_s):
        """Check-range step: apply the current setpoint and watch whether the tip finds the surface.

        Polls every POLL_S while VZ < VZ_FULL_EXT_V, up to the check time or until stopped.

        Args:
            I_nA (float): check-range current setpoint in nA.
            to_s (float): check time in s.

        Returns:
            bool: True if VZ is still below full extension at the end (surface in range), else False.
        """
        st = self._ap_state()
        st["phase"] = f"check range (I = {I_nA} nA, {to_s:.0f} s)"
        self._ap_set_current(I_nA)
        tc = 0.0
        while True:
            vz, df = self._ap_read()
            if not (vz < VZ_FULL_EXT_V and tc < to_s and self._ap_user_ok()):
                break
            st["phase"] = f"check range: VZ {vz:+.1f} V, dF {df:+.2f} Hz, {to_s - tc:.0f} s left"
            self._ap_sleep(POLL_S)
            tc += POLL_S
        vz, df = self._ap_read()
        return vz < VZ_FULL_EXT_V

    def _ap_retract(self):
        """Retract step: set the current setpoint to 0 and wait for full retraction.

        Returns:
            bool: True once VZ <= VZ_RETRACTED_V; False on stop/abort or after RETRACT_TIMEOUT_S.
        """
        st = self._ap_state()
        st["phase"] = "retract (current setpoint 0)"
        self._ap_set_current(0)
        t0 = time.time()
        while True:
            vz, df = self._ap_read()
            if vz <= VZ_RETRACTED_V:
                return True
            if not self._ap_user_ok() or time.time() - t0 > RETRACT_TIMEOUT_S:
                return False
            st["phase"] = f"retract: VZ {vz:+.1f} V"
            self._ap_sleep(POLL_S)

    def _ap_coarse_interlock(self, df_limit_Hz):
        """Last check right before ANY THV5 coarse request, from fresh readings: tip fully retracted, setpoint 0,
        |dF| below the limit, no scan/GVP running, no stop. Returns None if safe, else the reason (no request sent).

        Args:
            df_limit_Hz (float): |dF| limit in Hz.

        Returns:
            str | None: None if a coarse step is safe, else the human-readable refusal reason.
        """
        if not self._ap_user_ok():
            return "stop / script-control 0"
        s = self.runner.rtquery_scan_gvp_status()
        if s.get("busy") or not s.get("ready", True):
            return f"scan/GVP running ({s.get('state')})"
        vz, df = self._ap_read()
        if vz > VZ_RETRACTED_V + 1.0:
            return f"tip not fully retracted (VZ {vz:+.1f} V > {VZ_RETRACTED_V + 1.0:+.0f} V)"
        iset = float(self.runner.connect().get("dsp-fbs-mx0-current-set"))
        if iset != 0.0:
            return f"current setpoint not 0 ({iset} nA)"
        if abs(df) >= df_limit_Hz:
            return f"|dF| {abs(df):.2f} Hz >= {df_limit_Hz} Hz"
        return None

    def _ap_coarse_down(self, n, v, p_us, df_limit_Hz):
        """Take one THV5 Z coarse burst downward after the interlock check.

        Also adds the steps to the shared HV5 step sum (spm_coarse).

        Args:
            n (int): number of coarse steps.
            v (int | float): step voltage in V.
            p_us (int | float): step period in us.
            df_limit_Hz (float): |dF| limit in Hz passed to the interlock.

        Returns:
            tuple: (c1, c2) HTTP status codes (int) of the two THV5 requests (set voltage, run burst).

        Raises:
            RuntimeError: if the interlock refuses the move (no request is sent then).
        """
        st = self._ap_state()
        why = self._ap_coarse_interlock(df_limit_Hz)
        if why:
            raise RuntimeError(f"coarse interlock: {why} -- NO THV5 request sent")
        st["phase"] = f"coarse: {n} step(s) Z down, {v} V, {p_us} us"
        c1 = self._ap_thv(f"coarse?v0={int(v)}&p0={int(p_us)}&a0=Z&c0=0")
        c2 = self._ap_thv(f"coarse?v={int(v)}&p0={int(p_us)}&a0=Z&c0={-int(n)}&bs=0")
        st["steps"] += int(n)
        st["marks"].append((time.time(), st["steps"]))
        try:                                             # shared HV5 step sum (one SUMMARY log line per approach)
            import spm_coarse as C
            C.add_steps("Z", -int(n))
        except Exception:
            pass
        return c1, c2

    def _ap_worker(self, P):
        """Background thread body running the approach loop until done, stopped or failed.

        Sets GXSM script-control to 1, then loops check range -> retract -> coarse down. Writes the final
        result into the state, the logs and one coarse SUMMARY line.

        Args:
            P (dict): validated parameters with keys "current_nA" (float), "steps" (int), "voltage_V" (int),
                "period_us" (int), "check_s" (float, s), "df_limit_Hz" (float), "max_steps" (int).

        Returns:
            None.
        """
        st = self._ap_state()
        reason = "?"
        try:
            self.runner.connect().set("script-control", "1")       # GXSM side abort switch (script-control 0 stops)
            vz, df = self._ap_read()
            self._ap_log(f"start: VZ {vz:+.1f} V, dF {df:+.2f} Hz; I {P['current_nA']} nA, {P['steps']} steps/cycle "
                         f"at {P['voltage_V']} V / {P['period_us']} us, check {P['check_s']:.0f} s, "
                         f"|dF| limit {P['df_limit_Hz']} Hz, max {P['max_steps']} steps", gxsm_log=True, params=P)
            while True:
                st["cycle"] += 1
                in_range = self._ap_check_range(P["current_nA"], P["check_s"])
                vz, df = st["vz"], st["df"]
                if in_range and self._ap_user_ok():
                    reason = f"DONE: surface in range, tip holds at VZ {vz:+.1f} V, dF {df:+.2f} Hz"
                    break
                if not self._ap_user_ok():
                    reason = "stopped by the operator" if st["stop"].is_set() else "aborted: GXSM script-control = 0"
                    break
                if abs(df) >= P["df_limit_Hz"]:
                    reason = f"STOP: |dF| {abs(df):.2f} Hz >= {P['df_limit_Hz']} Hz (VZ {vz:+.1f} V) -- check the tip / PLL"
                    break
                if st["steps"] + P["steps"] > P["max_steps"]:
                    reason = f"STOP: max {P['max_steps']} coarse steps reached without contact"
                    break
                if not self._ap_retract():
                    reason = ("stopped during retract" if not self._ap_user_ok()
                              else f"STOP: retract not complete after {RETRACT_TIMEOUT_S:.0f} s (VZ {st['vz']:+.1f} V) "
                                   "-- NO coarse step sent")
                    break
                if not self._ap_user_ok():                         # last check before moving
                    reason = "stopped before the coarse step"
                    break
                codes = self._ap_coarse_down(P["steps"], P["voltage_V"], P["period_us"], P["df_limit_Hz"])
                self._ap_sleep(POLL_S)
                vz, df = self._ap_read()
                self._ap_log(f"cycle {st['cycle']}: {P['steps']} step(s) down, total {st['steps']}; "
                             f"VZ {vz:+.1f} V, dF {df:+.2f} Hz", cycle=st["cycle"], steps=st["steps"],
                             vz=vz, df=df, thv=codes)
                if abs(df) > P["df_limit_Hz"]:
                    self._ap_log(f"|dF| {abs(df):.2f} Hz after the step -- waiting 1.5 s")
                    self._ap_sleep(1.5)
        except Exception as e:
            reason = f"ERROR: {type(e).__name__}: {e}"
            self._ap_thv_stop()
        finally:
            st["running"] = False
            st["phase"] = "idle"
            st["result"] = reason
            try:
                vz, df = self._ap_read()
                fin = f" -- final VZ {vz:+.1f} V, dF {df:+.2f} Hz"
            except Exception:
                fin = ""
            self._ap_log(f"finished after {st['cycle']} cycle(s), {st['steps']} step(s): {reason}{fin}",
                         gxsm_log=True, result=reason, steps=st["steps"])
            if st["steps"] and not self.runner.dry_run:   # coarse record: one line for all bursts of this approach
                try:
                    import spm_coarse as C
                    C.log_move(f"SUMMARY axis=Z- steps={st['steps']} volts={P['voltage_V']} period={P['period_us']} "
                               f"src=copilot-approach {C.sum_text()}", self.runner.connect().logev)
                except Exception:
                    pass

    # ---------- GUI callbacks ----------
    def approach_start(self, armed, current_nA, steps, voltage_V, period_us, check_s, df_limit_Hz, max_steps):
        """Gradio handler: validate parameters and start the auto-approach thread.

        Refuses below Control Level 3, without the arm box, on out-of-range parameters, while a scan/GVP
        runs or when the tip is already in range under feedback. In dry run only the THV5 requests are shown.

        Args:
            armed (bool): state of the "Arm auto approach" checkbox.
            current_nA (float): check-range current setpoint in nA (0.001..0.1).
            steps (int | float): coarse steps per cycle (1..10).
            voltage_V (int | float): coarse step voltage in V (10..100).
            period_us (int | float): coarse step period in us (200..5000).
            check_s (float): check-range time per cycle in s (5..120).
            df_limit_Hz (float): |dF| stop limit in Hz (0.5..20).
            max_steps (int | float): cap on total coarse steps per run (1..20000).

        Returns:
            str: Markdown status message for the message box.
        """
        st = self._ap_state()
        if st["running"]:
            return "Already running."
        if self.control_level < 3:
            return f"Blocked: auto approach is a Level-3 action (Control Level is {self.control_level})."
        if not armed:
            return "Tick **Arm auto approach** first."
        try:
            P = {"current_nA": float(current_nA), "steps": int(steps), "voltage_V": int(voltage_V),
                 "period_us": int(period_us), "check_s": float(check_s), "df_limit_Hz": float(df_limit_Hz),
                 "max_steps": int(max_steps)}
        except (TypeError, ValueError) as e:
            return f"Bad parameter: {e}"
        bad = [k for k, lo, hi in (("current_nA", 0.001, 0.1), ("steps", 1, 10), ("voltage_V", 10, 100),
                                   ("period_us", 200, 5000), ("check_s", 5, 120), ("df_limit_Hz", 0.5, 20),
                                   ("max_steps", 1, 20000)) if not (lo <= P[k] <= hi)]
        if bad:
            return f"Out of the allowed range: {', '.join(bad)}"
        if self.runner.dry_run:
            return ("Dry run: would send per cycle  coarse?v0={v}&p0={p}&a0=Z&c0=0  and  "
                    "coarse?v={v}&p0={p}&a0=Z&c0=-{n}&bs=0  to {u}").format(
                        v=P["voltage_V"], p=P["period_us"], n=P["steps"], u=self._ap_thv_url())
        # pre-checks BEFORE anything is changed (no setpoint / script-control write yet)
        try:
            s = self.runner.rtquery_scan_gvp_status()
            if s.get("busy") or not s.get("ready", True):
                return f"Refused: a scan or GVP is running ({s.get('state')}) -- nothing changed."
            vz, df = self._ap_read()
            iset = float(self.runner.connect().get("dsp-fbs-mx0-current-set"))
        except Exception as e:
            return f"Refused: could not read the instrument state ({type(e).__name__}: {e}) -- nothing changed."
        if iset > 0 and VZ_RETRACTED_V + 2 < vz < VZ_FULL_EXT_V - 2:
            return (f"Refused: the tip is already in range under feedback (VZ {vz:+.1f} V, setpoint {iset} nA, "
                    f"dF {df:+.2f} Hz) -- nothing changed.")
        st.update(running=True, phase="starting", cycle=0, steps=0, t0=time.time(), result=None, params=P)
        st["trace"].clear()
        st["marks"].clear()
        st["stop"].clear()
        st["thread"] = threading.Thread(target=self._ap_worker, args=(P,), name="auto_approach", daemon=True)
        st["thread"].start()
        return "Auto approach started."

    def approach_stop(self):
        """Gradio handler: request the approach to stop and send the THV5 Z stop.

        The current setpoint is left unchanged.

        Returns:
            str: Markdown status message.
        """
        st = self._ap_state()
        st["stop"].set()
        code = self._ap_thv_stop() if not self.runner.dry_run else "dry-run"
        self._ap_log(f"STOP pressed (THV5 Z stop request: {code}); the current setpoint is left as it is",
                     gxsm_log=st["running"])
        return "Stop sent. " + ("The job ends at its next check (within 0.5 s)." if st["running"] else "")

    def approach_status_md(self):
        """Render the approach status panel.

        Returns:
            str: Markdown with phase, cycle, step count/progress bar, elapsed time, VZ (V), dF (Hz) and last result.
        """
        st = self._ap_state()
        P = st["params"] or APPROACH_DEFAULTS
        el = (time.time() - st["t0"]) if st["t0"] else 0.0
        head = "**RUNNING**" if st["running"] else "**idle**"
        vz = "--" if st["vz"] is None else f"{st['vz']:+.1f} V"
        df = "--" if st["df"] is None else f"{st['df']:+.2f} Hz"
        frac = min(1.0, st["steps"] / max(1, P["max_steps"]))
        bar = "#" * int(30 * frac) + "." * (30 - int(30 * frac))
        out = [f"{head} -- {st['phase']}",
               f"cycle **{st['cycle']}**, coarse steps **{st['steps']}** / max {P['max_steps']}  `[{bar}]`  "
               f"elapsed {int(el // 60)}:{int(el % 60):02d}",
               f"VZ **{vz}** (+{VZ_FULL_EXT_V:.0f} V = fully extended, {VZ_RETRACTED_V:.0f} V = retracted)  |  "
               f"dF **{df}** (limit {P['df_limit_Hz']} Hz)"]
        if st["result"]:
            out.append(f"Last result: **{st['result']}**")
        return "\n\n".join(out)

    def approach_log_text(self):
        """Return the approach log.

        Returns:
            str: log lines, newest first, newline-separated.
        """
        return "\n".join(reversed(self._ap_state()["log"]))

    def approach_figure(self):
        """Plot the VZ and dF traces of the current/last run.

        Closes the previously returned figure.

        Returns:
            matplotlib.figure.Figure: two stacked axes, VZ (V) and dF (Hz) vs. seconds since start over the last
            PLOT_WINDOW_S (scrolling), with dotted lines at coarse bursts and dashed limit lines.
        """
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        st = self._ap_state()
        old = st.get("fig")
        tr = list(st["trace"])
        fig, (a1, a2) = plt.subplots(2, 1, figsize=(9, 4.6), sharex=True)
        if tr:
            t0 = st["t0"] or tr[0][0]
            t_end = tr[-1][0]
            tr = [r for r in tr if r[0] >= t_end - PLOT_WINDOW_S]          # scrolling window: last PLOT_WINDOW_S
            t = [r[0] - t0 for r in tr]
            a1.plot(t, [r[1] for r in tr], lw=1.2, color="#1f5fa8")
            a2.plot(t, [r[2] for r in tr], lw=1.2, color="#b5461f")
            for tm, n in st["marks"]:
                if tm >= t_end - PLOT_WINDOW_S:
                    for ax in (a1, a2):
                        ax.axvline(tm - t0, color="0.6", lw=0.6, ls=":")
            a2.set_xlim(max(0.0, t_end - t0 - PLOT_WINDOW_S), max(t_end - t0, PLOT_WINDOW_S))
        a1.axhline(VZ_FULL_EXT_V, color="0.4", lw=0.8, ls="--")
        a1.axhline(VZ_RETRACTED_V, color="0.4", lw=0.8, ls="--")
        lim = (st["params"] or APPROACH_DEFAULTS)["df_limit_Hz"]
        for s in (1, -1):
            a2.axhline(s * lim, color="0.4", lw=0.8, ls="--")
        a1.set_ylabel("VZ (V)")
        a2.set_ylabel("dF (Hz)")
        a2.set_xlabel(f"time since start (s), last {PLOT_WINDOW_S:.0f} s; dotted = coarse burst")
        for ax in (a1, a2):
            ax.grid(alpha=0.25)
        fig.tight_layout()
        st["fig"] = fig
        if old is not None:
            plt.close(old)
        return fig

    def approach_view(self):
        """timer tick: redraw only if something changed

        Returns:
            tuple: (status_md, figure, log_text) -- status_md (str): Markdown status; figure
            (matplotlib.figure.Figure | gr.skip()): VZ/dF plot, skipped if unchanged; log_text (str | gr.skip()):
            log text, skipped if unchanged.
        """
        import gradio as gr
        st = self._ap_state()
        md = self.approach_status_md()
        if st["ver"] == st["drawn_ver"]:
            return md, gr.skip(), gr.skip()
        st["drawn_ver"] = st["ver"]
        return md, self.approach_figure(), self.approach_log_text()


def build_approach_tab(gr, backend):
    """Build the "Auto Approach" Gradio tab and wire its callbacks.

    Args:
        gr (module): the gradio module.
        backend (ApproachGuiMixin): GUI backend object providing the approach_* handlers.

    Returns:
        None.
    """
    D = APPROACH_DEFAULTS
    with gr.Tab("Auto Approach"):
        gr.Markdown("Coarse Z auto approach (operator procedure `autoapp-hv5.py`): check range at the current "
                    "setpoint -> if the tip reaches full extension, retract and take N coarse steps down -> repeat "
                    "until the tip holds in range. Stops on |dF| limit, max steps, **Stop**, or GXSM "
                    "`script-control` = 0. Level 3; needs the arm box.")
        ap_md = gr.Markdown(backend.approach_status_md(), container=True)
        with gr.Row():
            ap_arm = gr.Checkbox(value=False, label="Arm auto approach", scale=1)
            ap_start = gr.Button("Start approach", variant="primary", scale=1)
            ap_stop = gr.Button("STOP", variant="stop", scale=1)
        ap_msg = gr.Markdown()
        with gr.Row():
            ap_I = gr.Number(value=D["current_nA"], label="Current setpoint (nA)", minimum=0.001, maximum=0.1)
            ap_n = gr.Number(value=D["steps"], label="Coarse steps / cycle", precision=0, minimum=1, maximum=10)
            ap_v = gr.Number(value=D["voltage_V"], label="Step voltage (V)", precision=0, minimum=10, maximum=100)
            ap_p = gr.Number(value=D["period_us"], label="Step period (us)", precision=0, minimum=200, maximum=5000)
        with gr.Row():
            ap_to = gr.Number(value=D["check_s"], label="Check time / cycle (s)", minimum=5, maximum=120)
            ap_df = gr.Number(value=D["df_limit_Hz"], label="|dF| stop limit (Hz)", minimum=0.5, maximum=20)
            ap_max = gr.Number(value=D["max_steps"], label="Max coarse steps (run)", precision=0, minimum=1,
                               maximum=20000)
        ap_fig = gr.Plot(label="Watch: VZ and dFrequency")
        ap_log = gr.Textbox(label="Approach log (newest first; also logs/auto_approach.jsonl and the GXSM event log)",
                            lines=10, max_lines=10, interactive=False)
        ap_start.click(backend.approach_start, [ap_arm, ap_I, ap_n, ap_v, ap_p, ap_to, ap_df, ap_max], ap_msg)
        ap_stop.click(backend.approach_stop, None, ap_msg)
        gr.Timer(value=1.0, active=True).tick(backend.approach_view, None, [ap_md, ap_fig, ap_log],
                                              show_progress="hidden")
