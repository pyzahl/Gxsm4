"""copilot_agent/loop.py -- The agentic loop: perceive (live tick, scan-watch events) -> think (goal ...

Moved out of microscope_gradio_agent.py (2026-12-21 restructure)."""
import glob
import json
import os
import re
import time

import spm_scan_watch as SW

from .constants import (
    CONTINUE_AFTER_S, LIVE_FETCH_MIN_S, MAP_REFRESH_AFTER_S, MODEL_VRAM_MB, PROTECT_CHOICES, VRAM_LIMIT_MB,
)
from .common import _goal_ok, latest_session_folder, vram_used_mb


class AgentLoopMixin:
    """The agentic loop: perceive (live tick, scan-watch events) -> think (goal deliberation) -> decide (next playbook
    step -> task) -> act (execute the task's skill steps through the control-level / arm / lock gates) -> record
    (goal ledger, history, status). Level-1 steps can run on auto-confirm; level-2 steps always need a click."""

    def _ag_publish(self):
        """Executor status -> goal state, so the chat models know what is planned, done and waiting (no guessing).

        Writes state["executor"] = {"t", "plan", "target_xy_A", "steps", "done", "next", "next_runs_by_itself",
        "log" (last 4 lines)} of the plan's goal (or of the last proposal's goal). Errors are ignored.

        Returns:
            None.
        """
        pl = getattr(self, "_agent_plan", None)
        goal = (pl or {}).get("goal") or (getattr(self, "_agent_last", None) or {}).get("goal")
        if not pl or not _goal_ok(goal):
            return
        try:
            import spm_goals as G
            st = G.load_state(goal)
            nxt = pl["steps"][pl["next"]] if pl["next"] < len(pl["steps"]) else None
            st["executor"] = {"t": time.strftime("%Y-%m-%d %H:%M:%S"), "plan": pl["kind"], "target_xy_A": pl.get("target"),
                              "steps": [s["title"] for s in pl["steps"]], "done": pl["next"],
                              "next": nxt["title"] if nxt else None,
                              "next_runs_by_itself": bool(nxt and self._ag_step_auto(nxt)),
                              "log": pl["log"][-4:]}
            G.save_state(goal, st)
        except Exception:
            pass

    def _ag_plan_md(self):
        """Markdown view of the current executor plan (self._agent_plan); also publishes it to the goal state.

        Returns:
            str: plan kind and target (world A), numbered steps with level, approval mode (auto / click /
            auto-approve dips) and done / next marks, plus the last 12 log lines; "_No plan._" without a plan.
        """
        self._ag_publish()
        pl = getattr(self, "_agent_plan", None)
        if not pl:
            return "_No plan._"
        L = [f"**Plan: {pl['kind']}**, target {pl.get('target')} (world A)", ""]
        for i, s in enumerate(pl["steps"]):
            mark = "done" if i < pl["next"] else ("**next**" if i == pl["next"] else "")
            how = ", auto-approve dips" if s["auto"] == "dip" and self._ag_step_auto(s) else \
                (", click" if not self._ag_step_auto(s) else "")
            L.append(f"{i+1}. [L{s['level']}{how}] {s['title']}  {mark}")
        if pl["log"]:
            L += ["", "**Log**"] + [f"- {x}" for x in pl["log"][-12:]]
        return "\n".join(L)

    # ---- record: every plan, step result and wait goes to the goal ledger (the GUI message alone is lost) ----
    def _ag_ledger(self, rec, goal=None):
        """Append a record to the goal ledger (agent/goals/<goal>/ledger.jsonl); errors are ignored.

        Args:
            rec (dict): ledger record, at least {"kind": str, ...}.
            goal (str | None, optional): goal name; None = the plan's goal, else self._ag_cur_goal. Defaults to None.

        Returns:
            None.
        """
        import spm_goals as G
        pl = getattr(self, "_agent_plan", None) or {}
        goal = goal or pl.get("goal") or getattr(self, "_ag_cur_goal", None)
        if not _goal_ok(goal):
            return
        try:
            G.ledger_add(goal, rec)
        except Exception:
            pass

    def _ag_wait_reason(self, step, auto):
        """Why the executor does not run this step by itself (None = it would).

        Args:
            step (dict): plan step {"title", "level", "auto", "fn", "own_lock"}; "auto" is False/None (click),
                True (auto-capable), "dip" (needs the auto-approve-dips switch) or "xy" (needs the allow-XY switch).
            auto (bool): state of "Auto-confirm Level-1 steps".

        Returns:
            str | None: human-readable reason, or None if the step would run on auto-confirm.
        """
        a = step.get("auto")
        if a == "xy" and not getattr(self, "_ag_allow_xy", False):
            return "XY coarse step: needs the 'allow XY coarse' switch and your click"
        if a == "dip" and not getattr(self, "_ag_dip_auto", False):
            return "tip dip: 'auto-approve fine-tune dips' is off -- click Execute next step"
        if not a:
            return f"level-{step.get('level')} step: always waits for your click"
        if not auto:
            return "auto-confirm is off -- click Execute next step"
        return None

    def _ag_record_wait(self, why, step=None):
        """Record in the goal ledger why the executor waits (kind "agent_wait"), once per (plan kind, step, reason).

        Args:
            why (str): reason the plan waits.
            step (dict | None, optional): the waiting step; None = the plan's next step. Defaults to None.

        Returns:
            None.
        """
        pl = getattr(self, "_agent_plan", None) or {}
        key = (pl.get("kind"), pl.get("next"), why)
        if key == getattr(self, "_ag_last_wait", None):      # once per wait, not on every refresh
            return
        self._ag_last_wait = key
        self._ag_ledger({"kind": "agent_wait", "plan": pl.get("kind"),
                         "step": (step or {}).get("title") or (pl["steps"][pl["next"]]["title"]
                                                               if pl and pl["next"] < len(pl["steps"]) else None),
                         "why": why})

    # ---- execution ----
    def agent_exec_next(self, arm, auto):
        """Execute the next plan step(s) through the control-level, arm and operation-lock gates.

        Runs the next step; with auto-confirm it continues through the following auto-capable steps and stops at
        the first one that needs a click, at a blocked / cancelled gate, when the operator has acted (handover.py), at
        the session end, or at a step whose result dict has "error", "blocked", "stop" or the status "unverified" /
        "error". Every step result goes to the plan log and the goal ledger; waits are recorded.

        Args:
            arm (bool): "Arm agent actions" checkbox.
            auto (bool): "Auto-confirm Level-1 steps" checkbox.

        Returns:
            tuple: Gradio outputs [ex_msg, ex_plan]: Markdown messages of the executed steps (str) and the plan view
            (str, _ag_plan_md()).
        """
        pl = getattr(self, "_agent_plan", None)
        if not pl or pl["next"] >= len(pl["steps"]):
            return "Nothing to execute.", self._ag_plan_md()
        msgs = []
        while pl["next"] < len(pl["steps"]):
            st = pl["steps"][pl["next"]]
            why = self._ag_check_takeover(settings=not self._ag_live_state().get("scanning"))
            if why:                                  # the operator acted: hands off until they hand back
                msgs.append(self._ag_takeover_md(why))
                self._ag_record_wait("operator has control: " + why, st)
                break
            why = self._ag_session_block(st)
            if why:
                msgs.append(f"**WAITING:** {why}.")
                self._ag_record_wait(why, st)
                break
            blocked = self.require_control_level(st["level"], st["title"])
            if blocked:
                msgs.append(f"BLOCKED: needs control level {st['level']} (current {self.control_level}).")
                self._ag_record_wait(f"needs control level {st['level']} (current {self.control_level})", st)
                break
            cancelled = self.require_arm(arm, st["title"])
            if cancelled:
                msgs.append("CANCELLED: tick 'Arm agent actions'.")
                self._ag_record_wait("not armed ('Arm agent actions' off)", st)
                break
            try:
                if st.get("own_lock"):               # the step takes the operation lock itself (GVP execute)
                    res = st["fn"]()
                else:
                    res = self.run_microscope_operation("agent: " + st["title"][:40], st["fn"])
            except Exception as e:
                res = {"error": str(e)}
            ok = not (isinstance(res, dict) and (res.get("error") or res.get("blocked") or res.get("stop")
                                                 or res.get("status") in ("unverified", "error")))
            line = f"{time.strftime('%H:%M:%S')} step {pl['next']+1} {'OK' if ok else 'STOPPED'}: {st['title'][:60]} -> " \
                   f"{json.dumps(res, default=str)[:220]}"
            pl["log"].append(line)
            msgs.append(line)
            self._ag_ledger({"kind": "agent_step", "plan": pl.get("kind"), "n": pl["next"] + 1, "step": st["title"],
                             "ok": ok, "result": json.dumps(res, default=str)[:300]})
            if not ok:
                self._ag_record_wait(f"step stopped: {json.dumps(res, default=str)[:200]}", st)
                break
            pl["next"] += 1
            # auto-confirm continues only through auto-capable steps; level-2 steps always wait for a click
            if pl["next"] >= len(pl["steps"]):
                break
            if not auto or not self._ag_step_auto(pl["steps"][pl["next"]]):
                self._ag_record_wait(self._ag_wait_reason(pl["steps"][pl["next"]], auto) or "waits for your click",
                                     pl["steps"][pl["next"]])
                break
        return "\n\n".join(msgs), self._ag_plan_md()

    def _ag_step_auto(self, step):
        """Auto-capable step? 'dip' steps only with the separate 'auto-approve fine-tune dips' switch.

        'xy' (hyperjump) steps only with the hard 'allow XY coarse' switch.

        Args:
            step (dict): plan step with "auto" (False/None, True, "dip" or "xy").

        Returns:
            bool: True if the step may run without a click (auto-confirm still required).
        """
        a = step.get("auto")
        if a == "xy":                                    # hyperjump steps: only with the hard 'allow XY coarse' box
            return bool(getattr(self, "_ag_allow_xy", False))
        return bool(getattr(self, "_ag_dip_auto", False)) if a == "dip" else bool(a)

    def agent_set_dip_auto(self, on):
        """Switch 'Auto-approve fine-tune dips' (self._ag_dip_auto).

        Args:
            on (bool): new state.

        Returns:
            str: Markdown status (with the auto dip limit spm_goals.DIP_RULES["auto_max_A"] in A when on).
        """
        self._ag_dip_auto = bool(on)
        return ("**Auto-approve fine-tune dips ON:** agent dips up to "
                f"{__import__('spm_goals').DIP_RULES['auto_max_A']:.0f} A at 0 V run without a click (still needs Arm "
                "+ auto-confirm). Deeper dips always wait for you." if on else "Auto-approve fine-tune dips off.")

    # ---- start / continue plan (one button) ----
    def agent_play(self, goal, folder):
        """Start / continue plan: arm + auto-confirm + auto fine-tune dips + watch + continue, then carry on from
        where things stand: a running scan -> continue when it ends; a pending plan step -> execute it; nothing
        pending -> plan the goal's next step and start it. Returns the new checkbox values + message + plan.

        Also clears a pause ("user_stopped") and notes when the instrument is in AFM mode (the agent retracts to
        STM before its next move unless "AFM here" is used).

        Args:
            goal (str): selected goal; "(none)" or empty = no goal.
            folder (str): session data folder (unused here; part of the Gradio inputs).

        Returns:
            tuple: Gradio outputs [ex_arm, ex_auto, ex_dip_auto, lw_on, lw_cont, ex_msg, ex_plan]: five bools (all
            True), the Markdown message (str) and the plan view (str).
        """
        self._ag_armed = self._ag_auto = self._ag_dip_auto = self._ag_watch_on = True
        self._ag_sgoal = goal
        self._ag_live_state().pop("user_stopped", None)
        self._ag_handback()
        flags = (True, True, True, True, True)
        if not _goal_ok(goal):
            return (*flags, "**Start plan:** choose a goal first (Goal accordion).", self._ag_plan_md())
        if self.control_level < 1:
            return (*flags, f"**Start plan:** control level is {self.control_level}; it must be >= 1 for agent steps.",
                    self._ag_plan_md())
        note = ""
        try:
            s_ = self._ag_afm_state() or {}
            pl_ = getattr(self, "_agent_plan", None) or {}
            if s_.get("afm") and pl_.get("kind") not in ("afm", "afm_here"):
                note = (f"**AFM mode detected** ({s_['bias_mV']} mV, level {s_['level_nA']} nA): the agent switches back "
                        "to STM (safe retract, as Shift-F3) before its next frame move, range change or STM scan. To "
                        "keep AFM and stay here press **AFM here** instead.\n\n")
        except Exception:
            pass
        try:
            busy = (not self.runner.dry_run) and bool(self.scan_is_busy_report().get("busy"))
        except Exception:
            busy = False
        if busy:
            st = self._ag_live_state()
            st["scanning"] = True
            return (*flags, note + "**Plan running.** A scan is running: the agent watches it and continues when it ends.",
                    self._ag_plan_md())
        pl = getattr(self, "_agent_plan", None)
        if pl and pl["next"] < len(pl["steps"]):
            m, plan = self.agent_exec_next(True, True)
            return (*flags, note + "**Plan running:** continuing the pending step.\n\n" + m, plan)
        try:                                   # take in what changed meanwhile (operator verdicts, step done): advance
            import spm_goals as G
            G.playbook_state(goal, advance=True)
            self._ag_goal_cache = None
        except Exception:
            pass
        m, plan = self.goal_plan_next(goal)
        pl = getattr(self, "_agent_plan", None)
        if pl and pl.get("goal") == goal and pl["next"] == 0:
            m2, plan = self.agent_exec_next(True, True)
            m += "\n\n" + m2
        return (*flags, note + "**Plan running:** " + m, plan)

    def checkpoint_question(self, goal):
        """The plan's open operator question (or a short 'none') -- for the answer row next to 'Your response'.

        Args:
            goal (str): selected goal; "(none)" or empty = no goal.

        Returns:
            str: Markdown line with the pending question (from _ag_goal_step_cached), or a "none" note.
        """
        if not _goal_ok(goal):
            return "_Plan question: no goal chosen._"
        self._ag_goal_step_cached(goal)
        ask = getattr(self, "_ag_goal_ask", None)
        return (f"Goal **{goal}** -- " + (f"**the plan asks you:** {ask.split(' -> ')[0]}" if ask else
                                          "_no plan question pending._"))

    def checkpoint_choices(self, goal):
        """Verdict choices for the checkpoint answer dropdown: the plan's "verdicts" or the defaults.

        Args:
            goal (str): selected goal; "(none)" or empty = no goal.

        Returns:
            gradio.update: choices = list[str] (default ["confirmed", "not seen", "unclear"]), value = None.
        """
        import gradio as gr
        import spm_goals as G
        vv = None
        try:
            vv = (G.load_playbook(goal)[0] or {}).get("verdicts") if _goal_ok(goal) else None
        except Exception:
            pass
        vv = vv or ["confirmed", "not seen", "unclear"]
        return gr.update(choices=vv, value=None)

    def checkpoint_answer(self, goal, folder, verdict, comment):
        """Answer the plan's operator checkpoint in one click: record the verdict on the waiting candidate, then
        Start / continue plan. Same return as agent_play (checkbox values, message, plan).

        The method is "HR-AFM (CO tip)" if the question mentions AFM, else "STM zoom". Nothing is recorded unless the
        plan's current action is "ask_operator".

        Args:
            goal (str): selected goal; "(none)" or empty = no goal.
            folder (str): session data folder (passed on to agent_play).
            verdict (str | None): the operator's verdict.
            comment (str | None): optional comment (scan #, what was seen).

        Returns:
            tuple: Gradio outputs [ex_arm, ex_auto, ex_dip_auto, lw_on, lw_cont, ex_msg, ex_plan]: five bools
            (current flags, or agent_play's on success), the Markdown message (str) and the plan view (str).
        """
        import spm_goals as G
        flags = tuple(bool(getattr(self, k, False)) for k in ("_ag_armed", "_ag_auto", "_ag_dip_auto", "_ag_watch_on")) \
            + (bool(getattr(self, "_ag_watch_on", False)),)
        if not _goal_ok(goal):
            return (*flags, "**Answer:** choose a goal first.", self._ag_plan_md())
        if not verdict:
            return (*flags, "**Answer:** pick your verdict in the list first.", self._ag_plan_md())
        res = G.playbook_state(goal, advance=False)
        a = (res or {}).get("action") or {}
        if not res or a.get("action") not in ("ask_operator",):
            return (*flags, "**Answer:** the plan has no question pending right now -- nothing recorded.",
                    self._ag_plan_md())
        cid = a.get("candidate") or (res.get("candidate") or {}).get("id") or \
            (G.load_state(goal).get("playbook") or {}).get("candidate")
        q = str(a.get("question") or res["step"].get("question") or "")
        method = "HR-AFM (CO tip)" if "AFM" in q else "STM zoom"
        rec = self.goal_verdict(goal, cid, verdict, method, comment)
        self._ag_goal_cache = None
        out = self.agent_play(goal, folder)
        return (*out[:5], f"**{rec}**\n\n" + out[5], out[6])

    def agent_pause(self):
        """PAUSE / I take over: the agent runs no further step (no auto-confirm, no auto dips, no continuation after a
        scan); the scan watch keeps watching. A step already running (e.g. a GVP) is not cut off -- use Abort -> STM
        for that. Nothing is sent to the microscope here.

        Also switches Auto Z and AFM hold off and records "operator_pause" in the goal ledger.

        Returns:
            tuple: Gradio outputs [ex_arm, ex_auto, ex_dip_auto, ex_msg]: False, False, False and the Markdown
            message (str).
        """
        self._ag_armed = self._ag_auto = self._ag_dip_auto = False
        if (getattr(self, "_ag_autoz", None) or {}).get("on"):
            self._ag_autoz["on"] = False                             # operator takes over: no more Z steps
        if (getattr(self, "_ag_hold", None) or {}).get("on"):
            self._ag_hold["on"] = False
        self._ag_job_off()
        self._ag_live_state()["user_stopped"] = time.time()        # holds until Start / continue plan
        owner = getattr(self, "microscope_operation_owner", None)
        pl = getattr(self, "_agent_plan", None) or {}
        nxt = pl["steps"][pl["next"]]["title"] if pl and pl["next"] < len(pl["steps"]) else None
        self._ag_ledger({"kind": "operator_pause", "plan": pl.get("kind"), "next_step": nxt,
                         "running": (owner or {}).get("name")})
        run = (f" A step is still running (**{owner.get('name')}**) -- it finishes by itself; *Abort -> STM* cuts it "
               "off." if owner else "")
        return False, False, False, ("**PAUSED -- you have control.** The agent runs no step and does not continue "
                                     "after scans; the scan watch keeps watching." + run +
                                     " Press *Start / continue plan* to hand back.")

    HISTORY_KINDS = {"agent_plan", "agent_wait", "agent_step", "operator_pause", "deliberation", "tip_flag",
                     "tip_tune_dip", "new_site", "verdict", "candidate_absent", "operator_advice", "co_reconfigure_dip",
                     "co_reconfigure_pulse", "curiosity_detour", "curiosity_done", "curiosity_setting"}

    def agent_history_md(self, goal, n=30):
        """What the agent did and why, and why it waits -- from the goal ledger (newest first).

        Reads the last ~400 kB of ledger.jsonl and lists the records of HISTORY_KINDS.

        Args:
            goal (str): selected goal; "(none)" or empty = no goal.
            n (int, optional): max number of entries. Defaults to 30.

        Returns:
            str: Markdown bullet list ("- `MM-DD HH:MM` text"), or a placeholder note.
        """
        import spm_goals as G
        if not _goal_ok(goal):
            return "_Choose a goal (Job planning)._"
        try:
            with open(G.goal_path(goal, "ledger.jsonl"), "rb") as f:
                f.seek(0, 2)
                f.seek(max(0, f.tell() - 400_000))
                lines = f.read().decode("utf-8", "replace").splitlines()[1:]
        except OSError:
            return "_No ledger yet._"
        out = []
        for l in reversed(lines):
            try:
                r = json.loads(l)
            except ValueError:
                continue
            k = r.get("kind")
            if k not in self.HISTORY_KINDS:
                continue
            t = (r.get("logged") or "")[5:16].replace("T", " ")
            if k == "deliberation":
                c = r.get("choice") or {}
                txt = f"decided **{c.get('action')}** {c.get('candidate') or ''} -- {c.get('why') or ''}"
            elif k == "agent_plan":
                txt = f"plan **{r.get('plan')}** ({len(r.get('steps') or [])} steps) -- {r.get('why') or ''}"
            elif k == "agent_wait":
                txt = f"**waits**{' at ' + repr(r['step']) if r.get('step') else ''}: {r.get('why') or ''}" + \
                      (f" -- {r['msg'][:160]}" if r.get("msg") and not r.get("plan") else "")
            elif k == "agent_step":
                txt = f"step {r.get('n')} {'OK' if r.get('ok') else '**STOPPED**'}: {r.get('step')}" + \
                      ("" if r.get("ok") else f" -> {r.get('result', '')[:150]}")
            elif k == "operator_pause":
                txt = f"**you paused** (plan {r.get('plan')}, next: {r.get('next_step')}" + \
                      (f", running: {r['running']}" if r.get("running") else "") + ")"
            elif k == "tip_tune_dip":
                txt = f"tip dip {r.get('depth_A')} A at {r.get('contact_bias_V')} V, {r.get('xy')}"
            else:
                txt = f"{k}: " + " ".join(str(r.get(x)) for x in ("candidate", "verdict", "state", "label", "note",
                                                                  "comment", "text") if r.get(x))
            out.append(f"- `{t}` {txt}")
            if len(out) >= n:
                break
        return "\n".join(out) or "_Nothing recorded yet._"

    @staticmethod
    def agent_library_command(text):
        """Commands about the agent's own notes and about what may leave the lab. No instrument access.

        Args:
            text (str): 'notes', 'note ok|wrong|new n3', 'note [topic:] <text>' (the operator's own words, so it counts as
                confirmed), 'confidential [on|off]'.

        Returns:
            str: Markdown reply; "" if the text is no such command.
        """
        import spm_goals as G
        import spm_library as LIB
        t, low = text.strip(), text.strip().lower()
        if low in ("notes", "note"):
            return LIB.notes_md()
        m = re.fullmatch(r"notes? (ok|wrong|new) n?(\d+)", low)
        if m:
            return LIB.set_note(int(m.group(2)), m.group(1))
        m = re.fullmatch(r"note:? (?:(" + "|".join(LIB.TOPICS) + r"): *)?(.+)", t, re.I | re.S)
        if m:
            topic = (m.group(1) or LIB.guess_topics(m.group(2))[0]).lower()
            n, how = LIB.add_note(m.group(2), topic, "operator", status="ok")
            return f"Noted as n{n} under '{topic}'." if n else f"Not noted ({how})."
        m = re.fullmatch(r"confidential(?: (on|off))?", low)
        if m:
            try:
                if m.group(1):
                    G.confidential(m.group(1) == "on")
            except (OSError, RuntimeError, ValueError) as e:
                return f"**Not switched:** {e}"
            return G.external_summary()
        return ""

    def agent_steer(self, goal, text):
        """One entry to steer the agent. '#3 zoom [len]' / '#3 afm' / '#3 avoid' (numbers of the live scan picture),
        'P75 zoom|afm|focus', 'zoom x y [len]', 'afm x y' (world A); anything else = advice for the planner.

        Further commands: 'O2 afm' / 'o# afm' (operator targets, latest one without a number), 'afm here',
        'new site [scan#]', 'advisor good|bad', 'co on|off', 'co reset'. Lengths / positions are in A (world).
        Sequences (copilot_agent/sequence.py): 'stop; tune; hyperjump; continue' (also ',', 'then', '->'),
        'seq' (status), 'seq resume', 'seq cancel'. Own notes: 'notes', 'note <text>', 'note ok n3', 'note wrong n3';
        'confidential on' / 'off'.

        Args:
            goal (str): selected goal; "(none)" or empty = no goal.
            text (str | None): the operator's command or advice.

        Returns:
            tuple: Gradio outputs [st_msg, st_in]: Markdown reply (str) and the new input box text (str: "" after a
            handled command, the unchanged text on an error).
        """
        import re
        import spm_goals as G
        t = (text or "").strip()
        if not t:
            return "Type a command or advice first.", text
        if not _goal_ok(goal):
            return "Choose a goal first (Job planning).", text
        self._ag_goal_cache = None
        low = t.lower()
        r = self.agent_library_command(t)                                      # notes, library, confidential mode
        if r:
            return r, ""
        if low.split()[0].rstrip(":") == "job":                                # a job in plain words (job.py)
            msg, ok = self.agent_job_command(goal, t)
            return msg, ("" if ok else text)
        if ";" in t or "->" in t or low.split()[0] in ("seq", "sequence"):     # operator sequence
            msg, ok = self.agent_seq_command(goal, t)
            return msg, ("" if ok else text)
        ids = self._ag_live_state().get("live_ids") or []
        m = re.match(r"^#\s*(\d+)\s+(zoom|afm|avoid|focus)\b\s*([-\d.]+)?", low)
        mo = re.match(r"^[o0]\s*#?\s*(\d*)\s*afm$", low)      # '0# afm', 'o# afm', 'o afm', '04 afm' -> an O target
        if mo:
            if mo.group(1):
                low = f"o{int(mo.group(1))} afm"
            else:                                             # no number: the latest drawn rectangle
                T_ = [x for x in G.load_state(goal).get("operator_targets") or [] if x.get("status") != "zoomed"]
                if not T_:
                    return "No operator target yet: draw a rectangle in GXSM and press 'Targets from GXSM rectangles'.", text
                low = f"{T_[-1]['id'].lower()} afm"
        mp = re.match(r"^(p\d+|o\d+)\s+(zoom|afm|focus)\b", low)
        mx = re.match(r"^(zoom|afm)\s+([-\d.]+)[\s,]+([-\d.]+)(?:\s+([-\d.]+))?", low)
        xy, what, L, label = None, None, None, ""
        wh, tgt_id = None, None
        if m:
            o = next((o for o in ids if o["n"] == int(m.group(1))), None)
            if o is None:
                return (f"No object #{m.group(1)} in the current live picture (numbers 1..{len(ids)}; they restart "
                        "with each scan)." if ids else "No numbered objects yet -- the live picture has none."), text
            xy, what, label = o["xy"], m.group(2), f"live #{o['n']} ({o['kind']})"
            L = float(m.group(3)) if m.group(3) else max(60.0, float(o.get("length_A") or 60) * 1.2)
        elif mx:
            xy, what, label = [float(mx.group(2)), float(mx.group(3))], mx.group(1), "position"
            L = float(mx.group(4)) if mx.group(4) else 100.0
        elif mp:
            cid, what = mp.group(1).upper(), mp.group(2)
            st = G.load_state(goal)
            if cid.startswith("P"):
                if cid not in st["candidates"]:
                    return f"Unknown candidate {cid}.", text
                if what == "afm":
                    G.request_afm(goal, cid, "operator")
                    G.discussion_add(goal, "operator", f"(steer) AFM on {cid} wanted")
                    return (f"**AFM wanted on {cid}:** the AFM steps take it first (CO-tip interrupt / strong-evidence "
                            "step). AFM itself still needs a CO tip and your Level-2 clicks."), ""
                return self.goal_focus(goal, cid), ""
            tg = next((x for x in st.get("operator_targets") or [] if x["id"] == cid), None)
            if not tg:
                return f"Unknown target {cid}.", text
            xy, what, label, L = tg["xy"], what, f"target {cid}", tg.get("length_A") or 100.0
            wh, tgt_id = tg.get("size_A"), cid               # a drawn GXSM rectangle: its exact w x h
        if xy is None and low in ("afm here", "stay afm", "keep afm", "afm stay"):
            return self.agent_afm_here(goal)[0], ""
        mn = re.match(r"^(new site|hyperjump done|coarse done|clear map)\s*(\d+)?$", low)
        if mn:
            return self.agent_new_site(goal, mn.group(2) or ""), ""
        if xy is None and low in ("advisor good", "advisor bad", "advice good", "advice bad"):
            self._advisor().label(goal, low.split()[1])
            return f"**Advisor rated {low.split()[1]}** (recorded in logs/advisor.jsonl for later evaluation).", ""
        if xy is None and low in ("co on", "co tip on", "co off", "co tip off"):
            on = low.endswith("on")
            self._advisor().label(goal, "co_on" if on else "co_off")
            r = self.goal_co_tip(goal, on)
            return (f"**{r}** " + ("The CO-tip interrupt takes over: AFM on the best target (Level-2 steps need your "
                                   "clicks)." if on else "The plan goes back to CO pickup when it needs a CO tip.")), ""
        if xy is None and low in ("co reset", "co-reset", "co again"):
            G.co_pick_count(goal, reset=True)
            self._advisor().label(goal, "co_reset")
            return "**CO pick:** counter reset -- the next pickup scans run again (Start / continue plan).", ""
        if xy is None:                                             # free text = advice for the planner
            G.discussion_add(goal, "operator", f"(advice) {t}")
            G.ledger_add(goal, {"kind": "operator_advice", "text": t})
            return ("**Advice recorded** in the goal discussion: the large model / chat and the next plan draft read "
                    "it. It does not change the running plan steps by itself -- for that use '#N zoom', '#N afm', "
                    "'P75 afm' or 'zoom x y'."), ""
        if what == "avoid":
            st = G.load_state(goal)
            st.setdefault("hazards", []).append({"xy": list(xy), "kind": "operator_avoid", "t": time.time(),
                                                 "height_A": None, "note": f"operator: avoid {label}"})
            G.save_state(goal, st)
            G.discussion_add(goal, "operator", f"(steer) avoid {label} at ({xy[0]:.0f}, {xy[1]:.0f}) A")
            return f"**Avoid:** {label} at ({xy[0]:.0f}, {xy[1]:.0f}) A is now a hazard (no frames / dips on it).", ""
        if what == "afm":                                          # in AFM mode: a window here, no new sequence
            r = self._ag_afm_here_add(goal, xy, L, label, wh=wh)
            if r:
                if tgt_id and "added as step" in r:           # imaged in AFM here: not also an STM zoom target
                    G.set_operator_target_status(goal, tgt_id, "afm_here", "AFM window in the current frame")
                return r, ""
        cid = G.nearest_candidate(goal, xy)
        if what == "afm" and cid:
            G.request_afm(goal, cid, f"operator via {label}")
            G.discussion_add(goal, "operator", f"(steer) AFM on {label} = candidate {cid}")
            return (f"**AFM wanted on {cid}** ({label}): the AFM steps take it first. AFM itself still needs a CO tip "
                    "and your Level-2 clicks."), ""
        if what == "focus" and cid:
            return self.goal_focus(goal, cid), ""
        tid = G.add_operator_target(goal, xy, L, f"{label}" + (" -- AFM wanted after the zoom" if what == "afm" else ""))
        G.discussion_add(goal, "operator", f"(steer) look closer at {label}: target {tid} at ({xy[0]:.0f}, "
                                           f"{xy[1]:.0f}) A" + (", AFM wanted" if what == "afm" else ""))
        extra = (" It is not a known candidate yet, so it is zoomed first; after the zoom type "
                 "'Pxx afm' with its new candidate id." if what == "afm" else "")
        return (f"**Target {tid}:** {label} at ({xy[0]:.0f}, {xy[1]:.0f}) A, ~{L:.0f} A -- zoomed next, before more "
                f"mapping (when the plan continues).{extra}"), ""

    # ---- protective action on severe events (operator option; default: warn only) ----
    def _ag_on_event(self, ev):
        """Scan-watch event callback: protective action on severe events (operator option; default: warn only).

        Tip trend events (TIP-BLUR, CO-SIGNATURE?) go to _ag_on_tip_event. For severe events, with control level
        >= 1, Arm on and a protect option other than "warn only": stop the scan, or stop + retract to STM.
        The action taken is written to ev["action"].

        Args:
            ev (dict): watch event with "kind" (str), "severity" ("info" | "warn" | "severe"), "msg", optional
                "scan", "row"; updated in place.

        Returns:
            None.
        """
        if ev.get("kind") in ("TIP-BLUR", "CO-SIGNATURE?"):
            try:
                self._ag_on_tip_event(ev)
            except Exception as e:
                ev["action"] = f"tip event handling failed: {e}"
            return
        if ev.get("severity") != "severe":
            return
        how = getattr(self, "_ag_protect", PROTECT_CHOICES[0])
        if how == PROTECT_CHOICES[0] or self.runner.dry_run:
            return
        if self.control_level < 1 or not getattr(self, "_ag_armed", False):
            ev["action"] = "no action (control level < 1 or agent not armed)"
            return
        try:
            if how == PROTECT_CHOICES[2]:
                msg, _ = self.agent_abort_to_stm(True)
                ev["action"] = "stopped scan + retracted to STM"
            else:
                self.run_microscope_operation("agent: protective stop", lambda: self.runner.call_gxsm(
                    "stopscan", name="agent_protect_stopscan"), blocking=True)
                ev["action"] = "stopped scan"
        except Exception as e:
            ev["action"] = f"protective action failed: {e}"

    AGENT_SCAN_PLANS = ("co_pick", "zoom", "survey", "tip_check", "tip_tune (re-measure)")

    def _ag_on_tip_event(self, ev):
        """In-scan tip trend (spm_scan_watch, operator 2026-12-19): a CO signature is marked, logged and posted for the
        operator's look (plus the advisor's CO check at the end of the scan); a blurring tip on a scan the AGENT
        started stops that scan and flags the tip degraded -> the goal playbook continues with a fine tune at a
        clean spot nearby (choose_dip_site), then resumes. Operator's own scans: mark + report only.

        Args:
            ev (dict): watch event with "kind" ("TIP-BLUR" or "CO-SIGNATURE?"), "msg", "scan", "row"; ev["action"]
                is set.

        Returns:
            None.
        """
        import spm_goals as G
        pl = getattr(self, "_agent_plan", None) or {}
        goal = pl.get("goal") or getattr(self, "_ag_sgoal", None)
        goal = None if goal in (None, "", "(none)") else goal
        rec = {"scan": ev.get("scan"), "row": ev.get("row"), "why": ev.get("msg")}
        if ev["kind"] == "CO-SIGNATURE?":
            if goal:
                G.ledger_add(goal, dict(rec, kind="co_signature"))
                G.discussion_add(goal, "system", f"(agent) CO signature? {ev.get('msg')} -- marked in the live "
                                 "picture; check the halo on the CO spots and type 'co on' if it is CO.")
            ev["action"] = "marked + reported"
            return
        agent_scan = pl.get("kind") in self.AGENT_SCAN_PLANS and pl.get("next", 0) >= len(pl.get("steps") or [1])
        armed = (getattr(self, "control_level", 0) >= 1 and getattr(self, "_ag_armed", False)
                 and not self.runner.dry_run)
        if goal:
            G.ledger_add(goal, dict(rec, kind="tip_blur", agent_scan=agent_scan, armed=armed))
        if not (agent_scan and armed and goal):
            ev["action"] = "marked only (" + ("not an agent scan" if not agent_scan else "agent not armed") + ")"
            if goal:
                G.discussion_add(goal, "system", f"(agent) tip getting blurry? {ev.get('msg')} -- marked; your call "
                                 "(the agent stops only its own scans).")
            return
        G.set_tip_flag(goal, "degraded", f"in-scan blur in {ev.get('scan')}: {ev.get('msg')}")
        self.run_microscope_operation("agent: stop blurry scan", lambda: self.runner.call_gxsm(
            "stopscan", name="agent_blur_stopscan"), blocking=True)
        G.discussion_add(goal, "system", f"(agent) stopped {ev.get('scan')}: {ev.get('msg')}. Tip flagged degraded "
                         "-> next: fine tune (gentle ladder) at a clean spot nearby, then back to the plan.")
        ev["action"] = "stopped scan, tip flagged degraded -> fine tune next"

    @staticmethod
    def _ag_scan_interrupted():
        """True if the last scan end in the gxsm event log is 'EndOfScan : interrupted' (stopped by hand).

        Reads the last 20 kB of the newest ~/Ev_*.log.

        Returns:
            bool: True if the last EndOfScan line says "interrupted"; False otherwise or on any error.
        """
        try:
            p = sorted(glob.glob(os.path.expanduser("~/Ev_*.log")), key=os.path.getmtime)[-1]
            with open(p, "rb") as f:
                f.seek(max(0, os.path.getsize(p) - 20000))
                tail = f.read().decode("utf-8", "replace").splitlines()
            ends = [ln for ln in tail if "EndOfScan" in ln]
            return bool(ends) and "interrupted" in ends[-1]
        except Exception:
            return False

    # ---- status panel ----
    def agent_set_flag(self, name, value):
        """Set a GUI flag attribute on the backend (checkbox / slider / dropdown -> self.<name>).

        Args:
            name (str): attribute name, e.g. "_ag_armed", "_ag_auto", "_ag_allow_xy", "_ag_hj_steps", "_ag_sgoal".
            value (Any): new value; strings are stored as is, anything else as bool(value).

        Returns:
            None.
        """
        setattr(self, name, bool(value) if not isinstance(value, str) else value)

    def _ag_goal_step_cached(self, goal):
        """The goal plan's current step, recomputed at most every 30 s (it reads the goal files).

        Also sets self._ag_goal_ask to the pending operator question (with how to answer it) or None.

        Args:
            goal (str): goal name.

        Returns:
            str | None: "<step id> -- <title>: next action **<action>** ..." (with waiting operator tests), an
            error note, or None if the goal has no plan.
        """
        c = getattr(self, "_ag_goal_cache", None)
        if c and c[0] == goal and time.time() - c[1] < 30:
            return c[2]
        txt, ask = None, None
        try:
            import spm_goals as G
            res = G.playbook_state(goal, advance=False)
            if res:
                a = res["action"]
                waits = [t for t in res.get("tests") or [] if t.get("ok") is None and "operator" in str(t.get("test"))]
                if a["action"] in ("ask_operator", "get_co_tip") or waits:
                    q = (a.get("question") or res["step"].get("question") or res["step"].get("title") or "")
                    cid = a.get("candidate") or (res.get("candidate") or {}).get("id") or \
                        (G.load_state(goal).get("playbook") or {}).get("candidate") or "?"
                    q = q.replace("{candidate}", str(cid))
                    vt = [t for t in res.get("tests") or [] if t.get("test") == "verdict_any"]
                    how = (f" -> Run tab: target id **{cid}**, choose the verdict, *Record verdict*, then *Start / "
                           f"continue plan*" if vt else " -> do it, then *Mark current step done* (Run tab) and *Start / "
                           "continue plan*")
                    if a["action"] == "get_co_tip":
                        how = (" -> the agent runs CO pickup scans (settings from procedures/co_tip.md); when the CO "
                               "spots show a halo type **co on** in *Steer the agent*")
                    ask = f"plan step {res['step']['id']}: {q.strip()}{how}"
                txt = (f"{res['step']['id']} -- {res['step'].get('title', '')}: next action **{a['action']}**"
                       + (f" on {a.get('candidate')}" if a.get("candidate") else "")
                       + (f"; waits for your check: {', '.join(t['test'] for t in waits)}" if waits else ""))
        except Exception as e:
            txt = f"(goal step not readable: {str(e)[:80]})"
        self._ag_goal_cache = (goal, time.time(), txt)
        self._ag_goal_ask = ask
        return txt

    def agent_status_md(self, compact=False):
        """One place that says what is going on and whether YOUR input is needed. No microscope calls: it reads
        the GUI's own state (executor plan, operation lock, scan watch, checkboxes, goal state).

        Args:
            compact (bool, optional): only headline, needed input, flags, goal step and tip line (Run tab).
                Defaults to False.

        Returns:
            str: Markdown status panel: "### <STATE>" headline (RUNNING / STOPPED / WAITING FOR YOU / SCANNING /
            PAUSED / IDLE), "Your input", the flags line, goal and tip lines and (not compact) plan progress,
            the last watch events and the live message.
        """
        arm, auto = bool(getattr(self, "_ag_armed", False)), bool(getattr(self, "_ag_auto", False))
        dipa, watch = bool(getattr(self, "_ag_dip_auto", False)), bool(getattr(self, "_ag_watch_on", False))
        goal = getattr(self, "_ag_sgoal", None)
        lvl = getattr(self, "control_level", 0)
        st = self._ag_live_state()
        owner = getattr(self, "microscope_operation_owner", None)
        pl = getattr(self, "_agent_plan", None)
        nxt = pl["steps"][pl["next"]] if pl and pl["next"] < len(pl["steps"]) else None
        last = (pl or {}).get("log", [])[-1:] or [""]
        scanning = bool(st.get("scanning"))
        rows = f" (row {st.get('rows')}/{st.get('ny')})" if scanning and st.get("rows") else ""
        # ---- the headline: exactly one state ----
        if owner:
            age = time.monotonic() - owner.get("started_monotonic", time.monotonic())
            head = f"RUNNING: {owner.get('name')} ({age:.0f} s)"
            need = None
        elif getattr(self, "_ag_takeover", None):
            head = f"PAUSED: {self._ag_takeover['why']}"
            need = "you have control; press **Start / continue plan** to hand back (a sequence: `seq resume`)"
        elif nxt and "STOPPED" in last[0]:
            head = f"STOPPED at step {pl['next'] + 1}/{len(pl['steps'])}: {nxt['title']}"
            need = "read the reason below, fix it, then *Execute next step* (or plan again / Abort -> STM)"
        elif nxt and not arm:
            head = f"WAITING FOR YOU: step {pl['next'] + 1}/{len(pl['steps'])} {nxt['title']}"
            need = "press **Start / continue plan** (or tick Arm, then *Execute next step*)"
        elif nxt and lvl < nxt["level"]:
            head = f"WAITING FOR YOU: step {pl['next'] + 1} needs control level {nxt['level']} (now {lvl})"
            need = "raise the control level"
        elif scanning and pl and pl["next"] >= len(pl["steps"]) and pl.get("kind", "").startswith("tip_"):
            head = (f"SCANNING{rows} -- {'TIP CHECK: bare Au on purpose, measuring base dF (new tip reference)' if pl['kind'] == 'tip_check' else 'RE-MEASURE after the dip: base dF on bare Au'}"
                    " -- the plan continues when it ends")
            need = None
        elif nxt and scanning and pl["next"] > 0:
            head = f"SCANNING{rows} -- then step {pl['next'] + 1}/{len(pl['steps'])}: {nxt['title']}"
            need = None if (auto and self._ag_step_auto(nxt)) else "after the scan: *Execute next step*"
        elif nxt:
            why = ("dip deeper than the auto limit or 'Auto-approve fine-tune dips' off" if nxt.get("auto") == "dip"
                   or (nxt.get("own_lock") and not self._ag_step_auto(nxt)) else
                   "Level-2 step: always your click" if nxt["level"] >= 2 else
                   "auto-confirm off" if not auto else "the first step of a plan starts with your click")
            head = f"WAITING FOR YOU: step {pl['next'] + 1}/{len(pl['steps'])} {nxt['title']}"
            need = f"press **Start / continue plan** or *Execute next step* ({why})"
        elif st.get("user_stopped"):
            head = "PAUSED: you stopped the scan -- the plan waits"
            need = "press **Start / continue plan** to carry on (after manual work / coarse move: *New site* first)"
        elif scanning:
            head = f"SCANNING{rows}"
            need = None if watch else "tick **Watch scan** so the agent continues when it ends"
        elif goal and goal != "(none)" and (self._ag_goal_step_cached(goal) or True) and getattr(self, "_ag_goal_ask", None):
            head = "WAITING FOR YOU: the plan needs your judgement"
            need = self._ag_goal_ask
        else:
            head = "IDLE: no plan pending, no scan running"
            need = ("press **Start / continue plan**" if goal and goal != "(none)" else
                    "choose a goal, or *Propose next step*")
        L = [f"### {head}"]
        if need:
            L.append(f"**Your input:** {need}")
        flags = (f"control level {lvl} | Arm {'ON' if arm else 'off'} | Auto-confirm {'ON' if auto else 'off'} | "
                 f"Auto dips {'ON' if dipa else 'off'} | XY coarse {('ALLOWED, ' + str(self._hj_steps()) + ' steps -Y') if getattr(self, '_ag_allow_xy', False) else 'off'} | "
                 f"Watch {'ON' if watch else 'off'}"
                 + ("" if not watch else f" | on severe event: {getattr(self, '_ag_protect', PROTECT_CHOICES[0])}"))
        if goal and goal != "(none)":
            try:
                import spm_goals as G
                cc = G.curiosity_cfg(goal)
                flags += (f" | Curiosity {cc['mode']}" + (f" ({cc['today']}/{cc['max_per_day']} today)"
                                                         if cc["mode"] != "off" else ""))
            except Exception:
                pass
        L.append(flags)
        if goal and goal != "(none)":
            try:
                import spm_goals as G
                gs = G.load_state(goal)
                op, tp = gs.get("tip_operator") or {}, gs.get("tip") or {}
                L.append(f"Goal **{goal}**: {self._ag_goal_step_cached(goal) or 'no plan'}")
                L.append(f"Tip: {op.get('state', 'auto (measured)')}"
                         + (f", target base dF {op['target_dF_Hz']} Hz" if op.get("target_dF_Hz") is not None else "")
                         + (f" | newest {tp.get('name', '?')[-3:]}: base dF {tp.get('base_dF_last_Hz')} Hz"
                            if tp.get("base_dF_last_Hz") is not None else ""))
            except Exception:
                pass
        if compact:
            return "\n\n".join(L)
        if pl:
            L.append(f"Plan **{pl['kind']}**: {pl['next']}/{len(pl['steps'])} steps done"
                     + (f"; last: `{last[0][:160]}`" if last[0] else ""))
        w = getattr(self, "_ag_scanwatch", None)
        if w is not None:
            ev = [e for e in w.events if e["kind"] != "ERR"][-3:]
            if ev:
                L.append("Watch events: " + " | ".join(f"{e['time']} {SW.sev_tag(e)}"
                                                       f"{e['kind']}" for e in reversed(ev)))
        if st.get("msg"):
            L.append(f"_{st['msg']}_")
        return "\n\n".join(L)

    # ---- continue the plan when a scan ends ----
    def _advisor(self):
        """The background shadow advisor (LLM second opinion, no authority; spm_advisor.py), created on first use.

        Returns:
            spm_advisor.ShadowAdvisor: the shared advisor (self._shadow_adv).
        """
        adv = getattr(self, "_shadow_adv", None)
        if adv is None:
            import spm_advisor
            adv = self._shadow_adv = spm_advisor.ShadowAdvisor(vram_used_mb, MODEL_VRAM_MB, VRAM_LIMIT_MB)
        return adv

    def advisor_enable(self, on):
        """Switch the LLM shadow advisor on or off.

        Args:
            on (bool): new state.

        Returns:
            str: Markdown status message.
        """
        self._advisor().enabled = bool(on)
        return ("**LLM advisor on** (background, shadow only: it never executes; at most one call per 10 min, GPU only "
                "when VRAM and RAM allow)." if on else "LLM advisor off.")

    ADV_SPONT_CO_S = 0.0         # CO check on EVERY finished ordinary STM scan while no CO tip is known (operator, 12-19)

    def _advisor_submit(self, sgoal, folder, prev_plan, m):
        """After a goal step was decided: a CO check after CO-related scans, else a next-step opinion -- only when
        the decision is a major one (the plan kind changed, or the agent waits / asks).

        A CO check is also submitted after an ordinary zoom/survey scan at the reference gap while no CO tip is
        known (spontaneous pickup). Errors are ignored.

        Args:
            sgoal (str): selected goal.
            folder (str): session data folder.
            prev_plan (dict | None): the executor plan before the decision (its "kind" is compared).
            m (str): the decision message (whitespace collapsed, first 400 chars sent).

        Returns:
            None.
        """
        try:
            import spm_advisor
            pl = getattr(self, "_agent_plan", None)
            a = getattr(self, "_ag_last_action", None) or {}
            new_kind = pl.get("kind") if pl and pl["next"] < len(pl["steps"]) else None
            det = {"plan": new_kind, "steps": [s["title"] for s in (pl or {}).get("steps", [])[:4]] if new_kind else [],
                   "action": {k: a.get(k) for k in ("action", "why", "step", "candidate") if k in a},
                   "msg": re.sub(r"\s+", " ", m or "")[:400]}
            pk = (prev_plan or {}).get("kind")
            import spm_goals as G
            gs = G.load_state(sgoal)
            tip = gs.get("tip") or {}
            spont = (pk in ("zoom", "survey") and not gs.get("co_tip") and tip.get("at_ref_gap")
                     and time.time() - getattr(self, "_adv_spont_t", 0) > self.ADV_SPONT_CO_S)
            if pk in spm_advisor.CO_PLANS:
                self._advisor().submit("co_check", sgoal, folder, det, prev_plan=pk)
            elif spont:
                # a CO can also be picked up during ordinary STM scans at the reference gap (2026-12-12: CO halo
                # in a zoom series, seen by the operator only): look for it now and then, not only after pickup scans
                self._adv_spont_t = time.time()
                self._advisor().submit("co_check", sgoal, folder, dict(det, note="ordinary STM scan, no CO tip "
                                       "known: check for a spontaneous pickup (halo on the CO spots)"), prev_plan=pk)
            elif new_kind != pk or new_kind is None:
                self._advisor().submit("next_step", sgoal, folder, det, prev_plan=pk)
        except Exception:
            pass

    def _ag_continue(self, cont, auto, arm, folder, scen, be, live, goal, sgoal=None):
        """Decide and act when a scan has ended (called by agent_live_tick after CONTINUE_AFTER_S).

        Order: an "AFM here" plan that is done -> stay; goal selected, continuation on and no plan pending ->
        deliberate (baseline), plan the goal's next step and start it on auto-confirm; a pending plan step -> run it
        on auto-confirm or record the wait; else (continuation on) -> advisor proposal, turned into a zoom / AFM plan
        for "rescan_patch" / "move_tip_to_candidate".

        Args:
            cont (bool): "Continue toward goal when the scan ends".
            auto (bool): auto-confirm Level-1 steps.
            arm (bool): Arm agent actions.
            folder (str): session data folder.
            scen (str): advisor scenario name.
            be (str): advisor reasoning backend (constants.BACKENDS).
            live (bool): include live readbacks in the advisor context.
            goal (str | None): advisor goal / hint text.
            sgoal (str | None, optional): selected goal (playbook). Defaults to None.

        Returns:
            dict: subset of {"msg" (str), "plan" (str), "prop_md" (str), "prop_json" (dict), "prop_map"
            (matplotlib Figure | None)} to update in the GUI; {} if nothing to do.
        """
        out = {}
        _pl = getattr(self, "_agent_plan", None)
        plan_pending = bool(_pl and _pl["next"] < len(_pl["steps"]))
        if _pl and _pl.get("kind") == "afm_here" and not plan_pending:
            # 'AFM here' (operator request): stay at this location, no automatic next step that moves away
            return {"msg": "**AFM here: done -- the agent stays.** Steer it (e.g. 'afm here' again, a window, Z "
                           "follow-ups) or press *Start / continue plan*: it switches back to STM before moving."}
        if cont and sgoal and sgoal != "(none)" and not plan_pending:
            # a scientific goal is active and no plan is pending: update the evidence, follow the playbook
            md, fig, js = self._goal_think(sgoal, folder, "baseline (rules, instant)")
            m, plan = self.goal_plan_next(sgoal)
            self._advisor_submit(sgoal, folder, _pl, m)
            pl = getattr(self, "_agent_plan", None)
            started = ""
            if auto and pl and pl.get("goal") == sgoal and pl["next"] == 0 and pl["steps"] and \
                    self._ag_step_auto(pl["steps"][0]):
                m2, plan = self.agent_exec_next(arm, True)          # auto-confirm: start the new plan at once
                started = "\n\n**Auto-confirm: started.**\n\n" + m2
            elif pl and pl["next"] < len(pl["steps"]):
                why = self._ag_wait_reason(pl["steps"][pl["next"]], auto) or "first step needs your click"
                self._ag_record_wait(why)
                started = f"\n\n**Waiting:** {why}"
            out.update(prop_md=md, prop_map=fig, prop_json=js, plan=plan,
                       msg="**Scan done -> goal step:** " + m + started)
            return out
        pl = getattr(self, "_agent_plan", None)
        if pl and pl["next"] < len(pl["steps"]):
            nxt = pl["steps"][pl["next"]]
            if auto and self._ag_step_auto(nxt):
                out["msg"], out["plan"] = self.agent_exec_next(arm, True)
                out["msg"] = "**Scan done -> continuing the plan.**\n\n" + out["msg"]
            else:
                self._ag_record_wait(self._ag_wait_reason(nxt, auto) or "waits for your click", nxt)
                out["msg"] = (f"**Scan done.** Next plan step: *{nxt['title']}* -- "
                              f"{'click Execute next step' if not self._ag_step_auto(nxt) else 'click Execute (auto-confirm off)'}.")
                out["plan"] = self._ag_plan_md()
            return out
        if not cont:
            return out
        md, js, folder, fig = self.agent_propose(folder, scen, be, live, goal)
        out.update(prop_md=md, prop_json=js, prop_map=fig)
        prop = (getattr(self, "_agent_last", None) or {}).get("proposal") or {}
        act = prop.get("action")
        kind = {"rescan_patch": "zoom", "move_tip_to_candidate": "afm"}.get(act)
        if kind and (getattr(self, "_agent_last", {}) or {}).get("valid"):
            if kind == "afm" and "afm" not in (goal or "").lower() and "co" not in (scen or ""):
                kind = "zoom"
            m, plan = self.agent_plan(kind, None)
            out["plan"] = plan
            appr = self._agent_last.get("needs_operator_approval")
            if auto and not appr:
                m2, plan = self.agent_exec_next(arm, True)
                out["plan"], m = plan, m + "\n\n" + m2
            else:
                m += "\n\n**Waiting for your confirmation:** click *Execute next step*."
            out["msg"] = "**Scan done -> next move toward the goal:** " + m
        else:
            out["msg"] = f"**Scan done -> proposal: {act}** (no automatic plan for this action; see the proposal above)."
        return out

    def agent_live_tick(self, watch_on, cont, auto, arm, protect, folder, scen, be, live, goal, sgoal=None):
        """GUI timer (every 2 s): the perceive step of the agentic loop.

        Starts/stops the scan watch, follows the running scan (new scan / repeat wrap, finished, stopped by hand),
        analyses the new lines (_ag_live_analyse, at most every LIVE_FETCH_MIN_S), notices logged coarse moves,
        continues the plan CONTINUE_AFTER_S after a scan end (_ag_continue) unless paused, and refreshes the coverage
        map MAP_REFRESH_AFTER_S after a scan. Also stores the checkbox states on the backend.

        Args:
            watch_on (bool): "Watch scan".
            cont (bool): "Continue toward goal when the scan ends".
            auto (bool): auto-confirm Level-1 steps.
            arm (bool): Arm agent actions.
            protect (str): action on severe events, one of constants.PROTECT_CHOICES.
            folder (str): session data folder (empty = running session).
            scen (str): advisor scenario name.
            be (str): advisor reasoning backend.
            live (bool): include live readbacks in the advisor context.
            goal (str | None): advisor goal / hint text.
            sgoal (str | None, optional): selected goal. Defaults to None.

        Returns:
            tuple: Gradio outputs [lw_fig, lw_md, ag_out, ag_json, ag_map, ex_plan, ex_msg]: live picture
            (matplotlib Figure or gr.update()), watch summary Markdown (str), advisor proposal Markdown, proposal
            JSON (dict), sample map figure, plan view (str) and message (str) -- each gr.update() when unchanged.
        """
        import gradio as gr
        keep = gr.update()
        st = self._ag_live_state()
        self._ag_watch_on, self._ag_sgoal = bool(watch_on), sgoal
        self._ag_armed, self._ag_auto = bool(arm), bool(auto)
        if not watch_on:
            w = getattr(self, "_ag_scanwatch", None)
            if w is not None and w.running:
                w.stop()
            return keep, "_Scan watch off._", keep, keep, keep, keep, keep
        folder = (folder or "").strip() or latest_session_folder()
        self._ag_folder = folder
        w = self._ag_watch_obj(folder)
        if not w.running:
            w.start()
        self._ag_armed, self._ag_protect, self._ag_auto, self._ag_sgoal = bool(arm), protect, bool(auto), sgoal
        res = dict(fig=keep, prop_md=keep, prop_json=keep, prop_map=keep, plan=keep, msg=keep)
        cm = self._ag_coarse_watch(sgoal)                   # log files only (no PySHM)
        if cm:
            res["msg"] = cm
        if not self.runner.dry_run and not getattr(self, "microscope_operation_owner", None):
            tk = self._ag_takeover_tick(bool((arm and auto) or self._ag_seq_active() or self._ag_order_active()))   # event log only (no PySHM)
            if tk:
                res["msg"] = tk
            try:
                busy = bool(self.scan_is_busy_report().get("busy"))
                y = self.current_scan_line_index(0)
                wrapped = st["scanning"] and 0 <= y < st["y"] - 10      # repeat mode: next scan started
                # 2026-12-18 loop (scans 1017-1020, a restart every ~40 s): the agent's own stop + start falls between two
                # ticks, busy never reads False, only the line index drops -> taken as a finished repeat scan -> continue
                # -> stop + start again. A drop right after the agent's own start is a NEW scan, not a finished one.
                own_restart = wrapped and time.time() - getattr(self, "_ag_started_t", 0.0) < 120.0
                if (busy and not st["scanning"]) or wrapped:
                    if wrapped and not own_restart:
                        st["finished_t"] = time.time()
                        st["map_due"] = time.time() + MAP_REFRESH_AFTER_S
                    st.update(scanning=True, settings=None, y=-1, hazards=set(), live_ids=[])
                    self.runner.invalidate_channel_roles()          # channels are set up by the HwI at scan start
                    if getattr(self, "_ag_scanwatch", None) is not None:
                        self._ag_scanwatch.marks = {"scan": None, "items": []}     # marks belong to one scan
                    w.afm_mode = w.afm_mode and busy
                if st["scanning"] and y != st["y"] and time.time() - st["t_fetch"] >= LIVE_FETCH_MIN_S:
                    st["t_fetch"], st["y"] = time.time(), y
                    self._ag_live_analyse(st)
                    res["fig"] = st["fig"]
                if st["scanning"] and not busy:
                    st["scanning"], st["finished_t"] = False, time.time()
                    st["map_due"] = time.time() + MAP_REFRESH_AFTER_S
                    self._ag_live_analyse(st)
                    res["fig"] = st["fig"]
                    if self._ag_scan_interrupted() and not (self._ag_seq_active() or self._ag_order_active()):   # those stop on purpose
                        # the operator stopped the scan on purpose (manual work, coarse move, ...): do NOT continue
                        st["finished_t"], st["user_stopped"] = None, time.time()
                        res["msg"] = ("**You stopped the scan -> the plan is paused** (no automatic next step). "
                                      "Press *Start / continue plan* when you want it to carry on.")
            except Exception as e:
                st["msg"] = f"live view: {str(e)[:120]}"
            if st.get("user_stopped"):
                st["finished_t"] = None                  # paused by the operator: no automatic continuation at all
            try:
                jm = self._ag_order_tick()               # a job (job.py) starts the sequences it needs
                if jm:
                    res["msg"] = jm
            except Exception as e:
                res["msg"] = f"job failed: {e}"
            if self._ag_order_active():
                st["finished_t"] = None                  # the goal plan does not continue meanwhile
            if self._ag_seq_active():                    # an operator sequence drives the agent meanwhile
                st["finished_t"] = None
                try:
                    sm = self._ag_seq_tick()
                    if sm:
                        res["msg"] = sm
                except Exception as e:
                    res["msg"] = f"sequence failed: {e}"
            if st["finished_t"] and time.time() - st["finished_t"] > CONTINUE_AFTER_S:
                st["finished_t"] = None
                try:
                    c = self._ag_continue(cont, auto, arm, folder, scen, be, live, goal, sgoal)
                    for k in ("prop_md", "prop_json", "prop_map", "plan", "msg"):
                        if k in c:
                            res[k] = c[k]
                except Exception as e:
                    res["msg"] = f"continue failed: {e}"
        st.setdefault("map_due", time.time())             # first map right after the watch starts
        if st.get("map_due") and time.time() >= st["map_due"] and _goal_ok(sgoal):
            st["map_due"] = None
            self._ag_map_refresh_async(sgoal, folder)
        if st.pop("fig_new", False) and st.get("fig") is not None:
            res["fig"] = st["fig"]
        md = w.summary_md() + (f"\n\n_{st['msg']}_" if st.get("msg") else "")
        leg = [f"#{o['n']} = {o['cid']}" for o in st.get("live_ids") or [] if o.get("cid")]
        if leg:
            md += "\n\n**Live picture:** " + ", ".join(leg) + " (others: no known candidate)"
        try:
            md += "\n\n" + self._advisor().summary_md()
        except Exception:
            pass
        return res["fig"], md, res["prop_md"], res["prop_json"], res["prop_map"], res["plan"], res["msg"]

    # ---- run ----
    def goal_think(self, goal, folder, backend):
        """"Update evidence + next step" (Run tab): deliberate on the goal and show the exploration map.

        Args:
            goal (str): selected goal.
            folder (str): session data folder (empty = running session).
            backend (str): reasoning backend (constants.BACKENDS).

        Returns:
            tuple: Gradio outputs [sg_md, sg_fig, sg_json, sg_nav]: notebook Markdown (str), candidate figure
            (matplotlib Figure | None), reasoning JSON (dict) and exploration map (matplotlib Figure | None).
        """
        md, fig, js = self._goal_think(goal, folder, backend)
        return md, fig, js, self.goal_nav_figure(goal)

    def _goal_think(self, goal, folder, backend):
        """Deliberate on the goal (spm_goals.deliberate): ingest new scans, assess candidates, choose the next action.

        The ollama backend falls back to the rule baseline if the GPU has not enough free VRAM; images of the goal
        references are passed to the model. Stores the result in self._goal_last.

        Args:
            goal (str): goal name; "(none)" or empty = no goal.
            folder (str): session data folder (empty = running session).
            backend (str): reasoning backend (constants.BACKENDS).

        Returns:
            tuple: (notebook_md, fig, js):
                - str: notebook Markdown (or why nothing was done: no goal / no plan).
                - matplotlib.figure.Figure | None: candidate picture of the chosen candidate.
                - dict: {"playbook" (tests, status, trail, action), "candidates" (first 10), "reasoning",
                  "problems"}; {} if nothing was done.
        """
        import spm_goals as G
        if not _goal_ok(goal):
            return "Choose a goal.", None, {}
        if not os.path.exists(G.goal_path(goal, "plan.md")):
            return "No plan yet: develop one in the Discussion and Plan tabs first.", None, {}
        folder = (folder or "").strip() or latest_session_folder()
        be, cpu = "baseline", False
        if backend.startswith("ollama"):
            be, cpu = "ollama", "CPU" in backend
            if not cpu:
                v = vram_used_mb()
                if v is None or v + MODEL_VRAM_MB > VRAM_LIMIT_MB:
                    be = "baseline"
        r = G.deliberate(goal, folder, backend=be, images=G._chat_images(goal) if be != "baseline" else (),
                         cpu_only=cpu)
        fig = None
        try:
            cid = (r.get("chosen") or {}).get("candidate")
            if r["assessment"]["candidates"]:
                fig = G.candidate_figure(goal, folder, cid)
        except Exception as e:
            r["notebook_md"] += f"\n\n(candidate picture failed: {e})"
        self._goal_last = r
        js = {"playbook": {k: v for k, v in (r.get("playbook") or {}).items() if k in ("tests", "status", "trail", "action")},
              "candidates": r["assessment"]["candidates"][:10], "reasoning": r["reasoning"], "problems": r["problems"]}
        return r["notebook_md"], fig, js

    def goal_plan_next(self, goal):
        """The plan's current action as an executor plan -- nothing runs yet. Recorded in the goal ledger: the
        new plan with its reason, or why no plan was made (refusal / question / nothing to do).

        Loop guard: a zoom/survey frame planned REPEAT_PLAN_MAX times in a row without progress sets the candidate
        aside (spm_goals.zoom_no_progress) and plans once more, or stops and asks for steering.

        Args:
            goal (str): selected goal.

        Returns:
            tuple: (msg, plan): Markdown message (str) and the plan view (str, _ag_plan_md()).
        """
        self._ag_cur_goal = goal
        before = getattr(self, "_agent_plan", None)
        self._ag_last_action = None
        m, plan = self._goal_plan_next(goal)
        pl = getattr(self, "_agent_plan", None)
        a = self._ag_last_action or {}
        if pl is not None and pl is not before and pl.get("kind") in ("zoom", "survey"):
            n = self._ag_same_plan_count(goal, pl)
            if n >= self.REPEAT_PLAN_MAX:
                # loop guard (2026-12-12: 30 identical zoom frames on P93 overnight): the same frame again without
                # anything changing -> that candidate's zoom failed, plan once more; without a candidate: ask
                import spm_goals as G
                cid = a.get("candidate")
                why = f"same {pl['kind']} frame planned {n + 1}x in a row without progress"
                self._agent_plan = before = None
                if cid:
                    G.zoom_no_progress(goal, cid, why)
                    m2, plan = self._goal_plan_next(goal)
                    m = f"**Loop guard:** {why} -- {cid} set aside, next move instead.\n\n" + m2
                    pl, a = getattr(self, "_agent_plan", None), self._ag_last_action or {}
                    if pl is not None and self._ag_same_plan_count(goal, pl) >= self.REPEAT_PLAN_MAX:
                        self._agent_plan = pl = None
                        m = f"**Loop guard:** {why}, and the next plan repeats too -- stopped, please steer."
                        plan = self._ag_plan_md()
                else:
                    pl = None
                    m = f"**Loop guard:** {why} -- stopped, please steer ('zoom x y', '#N zoom', 'new site', advice)."
                    plan = self._ag_plan_md()
        if pl is not None and pl is not before:
            self._ag_ledger({"kind": "agent_plan", "plan": pl.get("kind"), "step": a.get("step"),
                             "why": a.get("why"), "steps": [x["title"] for x in pl["steps"]],
                             "msg": re.sub(r"\s+", " ", m)[:400]}, goal)
        else:
            self._ag_ledger({"kind": "agent_wait", "plan": None, "step": a.get("step"), "why": a.get("why"),
                             "msg": re.sub(r"\s+", " ", m)[:400]}, goal)
        return m, plan

    REPEAT_PLAN_MAX = 2          # identical zoom/survey frames in a row; the next identical one is refused

    def _ag_same_plan_count(self, goal, pl):
        """How many agent_plan entries in a row (newest first) in the ledger have the same frame as pl; an operator
        input or a verdict in between resets it.

        Frames are compared by the plan kind and step titles 2-3 ("Frame centre -> target", "Scan geometry").

        Args:
            goal (str): goal name.
            pl (dict): executor plan {"kind", "steps", ...}.

        Returns:
            int: number of identical preceding plans.
        """
        import spm_goals as G
        sig = [x["title"] for x in pl["steps"]][1:3]          # 'Frame centre -> target' + 'Scan geometry'
        n = 0
        for r in reversed(G.ledger(goal)[-400:]):
            k = r.get("kind")
            if k == "agent_plan":
                if r.get("plan") == pl.get("kind") and (r.get("steps") or [])[1:3] == sig:
                    n += 1
                    continue
                break
            if k in ("verdict", "operator_advice", "operator_focus", "new_site", "co_tip", "agent_wait",
                     "zoom_no_progress", "operator_target_zoomed"):
                break
        return n

    def _goal_plan_next(self, goal):
        """Turn the goal playbook's current action into an executor plan (no ledger entry, no loop guard).

        zoom / survey / hrafm with a target -> agent_plan("zoom" | "survey" | "afm"), operator targets ("OP_zoom")
        with their precomputed frame; tip_check / get_co_tip / tip_tune -> the matching task plan; a hyperjump
        question with XY coarse allowed -> agent_plan_hyperjump; anything else -> a hint for the operator.
        Sets self._ag_last_action and, for frames, self._agent_last (a synthetic "rescan_patch" proposal).

        Args:
            goal (str): goal name; "(none)" or empty = no goal.

        Returns:
            tuple: (msg, plan): Markdown message (str) and the plan view (str).
        """
        import spm_goals as G
        if not _goal_ok(goal):
            return "Choose a goal.", self._ag_plan_md()
        res = G.playbook_state(goal, advance=False)
        if not res:
            return "No plan for this goal.", self._ag_plan_md()
        a = res["action"]
        self._ag_last_action = a
        sid = res["step"]["id"]
        if a["action"] in ("zoom", "hrafm", "survey") and a.get("target_xy_A"):
            p = a.get("params") or {}
            if res["step"]["id"] == "OP_zoom":           # operator target: frame already computed (shifted if needed)
                self._agent_last = {"proposal": {"action": "rescan_patch", "parameters": {"center_xy_A": a["target_xy_A"]}},
                                    "context": {"objects": []}, "valid": True, "needs_operator_approval": True,
                                    "goal": goal, "candidate": a.get("candidate")}
                m, plan = self.agent_plan("zoom", p.get("pixel_A", 0.5), range_A=p.get("range_A"), margin_frac=0.0)
                return f"Operator target {a.get('candidate')}: {a.get('nav')}. " + m, plan
            self._agent_last = {"proposal": {"action": "rescan_patch", "parameters": {"center_xy_A": a["target_xy_A"]}},
                                "context": {"objects": []}, "valid": True, "needs_operator_approval": True,
                                "goal": goal, "candidate": a.get("candidate")}
            if a["action"] in ("zoom", "survey"):
                m, plan = self.agent_plan(a["action"], p.get("pixel_A", 0.5), range_A=p.get("range_A"),
                                          margin_frac=0.0 if a["action"] == "survey" else 0.25)
            else:
                m, plan = self.agent_plan("afm", 0.75, range_A=p.get("range_A"), margin_frac=0.0)
            nav = f"\n\n_{a['nav']}_" if a.get("nav") else ""
            what = f"on {a.get('candidate')}" if a.get("candidate") else f"at {a['target_xy_A']}"
            return f"Plan step {sid}: {a['action']} {what}. " + m + nav, plan
        if a["action"] == "tip_check":
            m, plan = self.agent_plan_tip_check(goal)
            return f"Plan step {sid}: tip check (resumes {res.get('resumes')} afterwards). " + m, plan
        if a["action"] == "get_co_tip":
            m, plan = self.agent_plan_co_pick(goal)
            return f"Plan step {sid}: get a CO tip. " + m, plan
        if a["action"] == "tip_tune":
            m, plan = self.agent_plan_tip_tune(goal)
            return f"Plan step {sid}: tip fine tune (resumes {res.get('resumes')} afterwards). " + m, plan
        if a["action"] == "ask_operator" and "hyperjump" in str(a.get("question") or "") and \
                getattr(self, "_ag_allow_xy", False):
            m, plan = self.agent_plan_hyperjump(goal)
            return (f"Plan step {sid}: the reachable area is used up / messy -> hyperjump (XY coarse motion allowed). "
                    + m), plan
        hints = {"ask_operator": f"Plan step {sid} asks you: {a.get('question')}",
                 "tip_tune": f"Plan step {sid}: tune the tip (scenario tip_tune_metal, 'Propose next step'); dip only "
                             f">= 150 A from candidates. Resumes {res.get('resumes')} afterwards.",
                 "get_co_tip": f"Plan step {sid}: get a CO tip (scenario co_tip_hrafm). Tick 'CO tip on now' when you have it.",
                 "survey": f"Plan step {sid}: survey -- {a.get('nav') or 'no frame found'}"}
        return hints.get(a["action"], f"Plan step {sid}: {a['action']} -- no executor plan for it; do it and "
                                      f"'Mark step done'."), self._ag_plan_md()
