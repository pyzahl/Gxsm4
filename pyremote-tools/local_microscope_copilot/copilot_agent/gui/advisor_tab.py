"""copilot_agent/gui/advisor_tab.py -- methods used by the SPM Agent tab; mixed into MicroscopeGradioBackend

Moved out of microscope_gradio_agent.py (2026-12-21 restructure)."""
import datetime as dt
import json
import os
import shutil
import time

import spm_agent as A

from ..constants import (
    BACKENDS, DECISION_LOG, MODEL_VRAM_MB, VRAM_LIMIT_MB,
)
from ..common import _goal_ok, agent_files, latest_session_folder, scenarios, vram_used_mb
from ..gui.exec_controls import build_agent_exec_controls
from ..gui.goals_tab import build_goal_controls



def _agent_path(name):
    """Resolve an agent file name to a path inside spm_agent.AGENT_DIR, refusing anything that leaves it.

    Args:
        name (str): path relative to AGENT_DIR (e.g. "knowledge/tip_diagnostics.md").

    Returns:
        str | None: the absolute path, or None for an absolute name, a ".." component or a path that resolves
            (incl. symlinks) outside AGENT_DIR.
    """
    if not name or os.path.isabs(name) or ".." in name.replace("\\", "/").split("/"):
        return None
    root = os.path.realpath(A.AGENT_DIR)
    p = os.path.realpath(os.path.join(root, name))
    return p if p.startswith(root + os.sep) else None


class AgentGuiMixin:
    """methods used by the SPM Agent tab; mixed into MicroscopeGradioBackend"""

    def agent_propose(self, folder, scenario, backend, use_live, goal):
        """Advisor mode: propose a single next step for the session (nothing is executed).

        Builds the agent context from the session data (spm_agent.build_context, optional live read-only readbacks),
        asks the chosen reasoning backend for a proposal, enforces the hard facts (spm_agent.enforce), stores the
        result in self._agent_last and, if the context has a sample map, draws it with the proposal.

        Args:
            folder (str | None): session data folder; empty or None = folder of the running session
                (latest_session_folder()).
            scenario (str): scenario name (agent/scenarios/<name>.md), e.g. "tip_tune_metal".
            backend (str): one of constants.BACKENDS; "ollama GPU ..." is refused if VRAM in use + MODEL_VRAM_MB
                would exceed VRAM_LIMIT_MB, "ollama CPU ..." runs with cpu_only=True, anything else = rule baseline.
            use_live (bool): include live readbacks (read-only, ~2.5 s).
            goal (str | None): optional operator goal / hint, e.g. "object 2" or "target X Y" (absolute A).

        Returns:
            tuple: Gradio outputs [ag_out, ag_json, ag_folder, ag_map]:
                - str: Markdown report (decision summary, evidence, expected observation) or an error message.
                - dict: self._agent_last ("time", "folder", "scenario", "backend", "goal", "context", "proposal",
                  "valid", "problems", "needs_operator_approval"); {} or {"context": ctx} on early errors.
                - str: the session folder actually used.
                - matplotlib.figure.Figure | None: sample map picture (spm_observers.plot_map), None if unavailable.
        """
        folder = (folder or "").strip() or latest_session_folder()
        if not folder or not os.path.isdir(folder):
            return "**No session folder found.** Enter the data folder of the running session.", {}, folder, None
        try:
            ctx = A.build_context(folder, time.time(), scenario=scenario, mode="advisor", live=bool(use_live))
        except Exception as e:
            return f"**Context error:** `{e}`", {}, folder, None
        if goal and goal.strip():
            ctx["operator_goal"] = goal.strip()
            ctx["hard_facts"] = A.hard_facts(ctx)
        kw, be = {}, "baseline"
        if backend.startswith("ollama"):
            be = "ollama"
            gpu = "GPU" in backend
            if gpu:
                v = vram_used_mb()
                if v is None or v + MODEL_VRAM_MB > VRAM_LIMIT_MB:
                    return (f"**GPU run refused:** VRAM in use {v} MB + model about {MODEL_VRAM_MB} MB would exceed "
                            f"{VRAM_LIMIT_MB} MB. Use the CPU backend or try later."), {"context": ctx}, folder, None
            kw["cpu_only"] = not gpu
        try:
            prop = A.propose(ctx, backend=be, **kw)
        except Exception as e:
            prop = {"action": "invalid", "reason": f"backend error: {e}", "_backend": be}
        final, ok, probs, appr = A.enforce(prop, ctx)
        self._agent_last = {"time": ctx["time"], "folder": folder, "scenario": scenario, "backend": backend,
                            "goal": ctx.get("operator_goal"), "context": ctx, "proposal": final,
                            "valid": ok, "problems": probs, "needs_operator_approval": appr}
        md = "```\n" + A.summary(ctx, final, ok, probs, appr) + "\n```"
        if final.get("evidence"):
            md += "\n**Evidence:** " + "; ".join(str(x) for x in final["evidence"])
        if final.get("expected_observation"):
            md += f"\n\n**Expected observation:** {final['expected_observation']}"
        md += "\n\n*Advisor mode: nothing is executed. Record your response below.*"
        fig = None
        sm = ctx.get("sample_map") or {}
        if sm.get("name") and not sm.get("error"):
            try:
                import spm_session_review as R
                import spm_observers as O
                gr_ = R.group_scan_files(folder)
                key = next((k for k in gr_ if os.path.basename(k) == sm["name"]), None)
                if key:
                    dips = [d["xy"] for d in (ctx.get("playground") or {}).get("dip_sites") or []]
                    fig = O.plot_map(key, gr_[key], sm, proposal=final, dip_sites_world=dips,
                                     candidates=ctx.get("objects"))
            except Exception as e:
                md += f"\n\n(map picture failed: {e})"
        return md, self._agent_last, folder, fig

    def agent_log_response(self, response, comment):
        """Record the operator's response to the last advisor proposal (self._agent_last).

        Appends a JSON line to DECISION_LOG (gui_outputs/agent_decisions.jsonl, context reduced to a summary), a
        human-readable line to agent/sessions/<YYYY-MM-DD>.md and, for a goal-plan proposal, an entry to the goal
        discussion (spm_goals.discussion_add).

        Args:
            response (str): "accept", "reject", "edit / partly right" or "not sure".
            comment (str | None): free-text comment of the operator.

        Returns:
            str: status message naming where the response was logged, or "No proposal to respond to yet."
        """
        last = getattr(self, "_agent_last", None)
        if not last:
            return "No proposal to respond to yet."
        rec = {"logged": dt.datetime.now().isoformat(timespec="seconds"), "response": response,
               "comment": (comment or "").strip(), **{k: last[k] for k in last if k != "context"},
               "context_summary": {k: last["context"].get(k) for k in ("tip_state", "live", "thermal", "hard_facts",
                                                                      "last_action")}}
        os.makedirs(os.path.dirname(DECISION_LOG), exist_ok=True)
        with open(DECISION_LOG, "a") as f:
            f.write(json.dumps(rec, default=str) + "\n")
        # human-readable session note
        day = dt.datetime.now().strftime("%Y-%m-%d")
        p = os.path.join(A.AGENT_DIR, "sessions", day + ".md")
        new = not os.path.exists(p)
        with open(p, "a") as f:
            if new:
                f.write(f"# Agent session notes {day}\n\n")
            pr = last.get("proposal") or {}
            src = last.get("scenario") or ("goal " + last["goal"] if _goal_ok(last.get("goal")) else "?")
            f.write(f"- {last.get('time') or rec['logged']} [{src}, {pr.get('_backend') or 'plan'}] proposed "
                    f"**{pr.get('action')}** {json.dumps(pr.get('parameters') or {})}: {pr.get('reason') or ''}\n"
                    f"  - operator: **{response}**" + (f" -- {rec['comment']}" if rec["comment"] else "") + "\n")
        where = f"gui_outputs/agent_decisions.jsonl, agent/sessions/{day}.md"
        if _goal_ok(last.get("goal")):                  # a goal-plan proposal: the goal discussion gets it too
            import spm_goals as G
            pr = last.get("proposal") or {}
            G.discussion_add(last["goal"], "operator", f"(response to the plan's {pr.get('action')} "
                             f"{json.dumps(pr.get('parameters') or {})}: {response})"
                             + (f" {rec['comment']}" if rec["comment"] else ""))
            where += f", goal discussion ({last['goal']})"
        return f"Logged: {response}" + (f" ({rec['comment']})" if rec["comment"] else "") + f"  ->  {where}"

    def agent_load_file(self, name):
        """Read an agent text file.

        Args:
            name (str): path relative to spm_agent.AGENT_DIR, e.g. "instructions.md" or "knowledge/tip_diagnostics.md".

        Returns:
            str: file content (UTF-8), or "" if the file does not exist.
        """
        p = _agent_path(name)
        if p is None:
            return ""
        return open(p, encoding="utf-8").read() if os.path.exists(p) else ""

    def agent_save_file(self, name, text):
        """Save an agent text file, keeping the previous version in agent/.history/<name_with_underscores>.<timestamp>.

        Only memory.md, instructions.md, scenarios/*, knowledge/*.md and goals/*.md (no "..") may be written.

        Args:
            name (str): path relative to spm_agent.AGENT_DIR.
            text (str): new file content (Markdown).

        Returns:
            str: "Saved ..." status, or "Refused: unknown file." for a name outside the allowed set.
        """
        p = _agent_path(name)
        if p is not None and (name in ("memory.md", "instructions.md") or name.startswith("scenarios/") or
                              (name.startswith(("knowledge/", "goals/")) and name.endswith(".md"))):
            if os.path.exists(p):              # keep every version
                bdir = os.path.join(A.AGENT_DIR, ".history")
                os.makedirs(bdir, exist_ok=True)
                shutil.copy2(p, os.path.join(bdir, name.replace("/", "_") + "." +
                                             dt.datetime.now().strftime("%Y%m%d-%H%M%S")))
            with open(p, "w", encoding="utf-8") as f:
                f.write(text)
            return f"Saved {name} (previous version kept in agent/.history/)."
        return "Refused: unknown file."


def build_agent_tab(gr, backend):
    """Build the "SPM Agent" tab: status panel, take-over / play / AFM-here / new-site buttons, steering box, plan
    checkpoint question, agent history, executor and scan-watch controls (build_agent_exec_controls), job
    planning (build_goal_controls), manual advisor and the knowledge file editor; wires all events to the backend.

    Must be called inside an open Gradio Blocks context.

    Args:
        gr (module): the gradio module.
        backend (MicroscopeGradioBackend): backend with the agent mixins (agent_status_md, agent_propose,
            agent_steer, checkpoint_question, checkpoint_choices, agent_history_md, goal_choices, ...).

    Returns:
        None.
    """
    with gr.Tab("SPM Agent"):
        # layout, top to bottom: what is going on -> the plan's open question -> run controls + live scan;
        # job planning (goal / discussion / plan) and the manual advisor are set up once -> collapsed below
        ag_status = gr.Markdown(backend.agent_status_md(), elem_id="agent_status_panel",
                                container=True, label="Status")
        gr.Timer(value=3.0, active=True).tick(backend.agent_status_md, None, ag_status, show_progress="hidden")
        with gr.Row():
            tk_pause = gr.Button("PAUSE -- I take over", variant="stop", scale=1)
            tk_play = gr.Button("Start / continue plan", variant="primary", scale=1)
            tk_afm = gr.Button("AFM here: keep my AFM mode, stay at this frame", scale=1)
            tk_site = gr.Button("New site: coarse move done -> clear map memory", scale=1)
        with gr.Group():
            with gr.Row():
                st_in = gr.Textbox(label="Steer the agent", scale=5, lines=1,
                                   placeholder="stop; tune; hyperjump; continue (sequence)  |  "
                                               "#3 zoom | #3 afm | #2 avoid  (numbers of the live scan picture)  |  "
                                               "P75 afm | zoom x y [len]  |  afm here  |  co on / co off / co reset  |  advisor good / advisor bad  |  new site [scan#]  |  "
                                               "or plain advice for the planner")
                st_btn = gr.Button("Send", scale=1)
            st_msg = gr.Markdown()
        with gr.Group():
            cp_q = gr.Markdown("_No plan question pending._")
            with gr.Row():
                _g = backend.goal_choices()
                _cv = backend.checkpoint_choices(_g[1] if len(_g) > 1 else "(none)").get("choices") or []
                cp_verdict = gr.Dropdown(choices=_cv, value=None, allow_custom_value=True,
                                         label="Your answer to the plan's question (verdict)", scale=2)
                cp_comment = gr.Textbox(label="Comment (optional: scan #, what you saw)", scale=3)
                cp_btn = gr.Button("Answer & continue plan", variant="primary", scale=1)
        with gr.Accordion("Agent history: what it did, why -- and why it waits (newest first)", open=False):
            hist_btn = gr.Button("Refresh", size="sm")
            hist_md = gr.Markdown("_Press Refresh._")
        col_exec = gr.Column()                       # Execute + scan watch (filled below, needs the goal dropdown)
        col_goal = gr.Column()                       # job planning (filled below)
        with gr.Accordion("Advisor: propose a single next step (manual mode, nothing is executed)", open=False):
            gr.Markdown(
                "Proposes the next step from scan/GVP data, live readbacks (read-only), head temperature, your rules "
                "(`agent/*.md`) and similar past cases. Hard facts (frozen PLL, stale tip state, warm head, ...) "
                "override any model proposal. *Your response* rates this proposal only -- it does not move the plan.")
            with gr.Row():
                ag_folder = gr.Textbox(label="Session data folder (empty = running session)", value="", scale=3)
                ag_scen = gr.Dropdown(choices=scenarios(), value="tip_tune_metal", label="Scenario", scale=1)
            with gr.Row():
                ag_backend = gr.Dropdown(choices=BACKENDS, value=BACKENDS[0], label="Reasoning backend", scale=2)
                ag_live = gr.Checkbox(value=True, label="Include live readbacks (read-only, ~2.5 s)", scale=1)
            with gr.Row():
                ag_goal = gr.Textbox(label="Goal / hint (optional): 'object 2', 'target X Y' (absolute A as on GXSM)",
                                     placeholder="e.g. get a CO tip for HR-AFM on the twisted chains", scale=4)
                ag_pick = gr.Number(label="Pick object # (from the map)", value=None, precision=0, scale=1)
                ag_pick_btn = gr.Button("Use object #", scale=1)
            ag_btn = gr.Button("Propose next step", variant="primary")
            with gr.Row():
                ag_out = gr.Markdown()
                ag_map = gr.Plot(label="Sample map: world coordinates in the report = GXSM display; plot axes = "
                                       "local ScanX/ScanY (frame centre 0)")
            with gr.Row():
                ag_resp = gr.Radio(["accept", "reject", "edit / partly right", "not sure"], value="accept",
                                   label="Your response (to this proposal)", scale=2)
                ag_comment = gr.Textbox(label="Comment (why / what you would do instead)", scale=3)
            ag_log_btn = gr.Button("Record response")
            ag_log_msg = gr.Markdown()
            with gr.Accordion("Full context and proposal (JSON)", open=False):
                ag_json = gr.JSON()
        with gr.Accordion("Agent knowledge files (agent/*.md)", open=False):
            with gr.Row():
                ag_file = gr.Dropdown(choices=agent_files(), value="instructions.md", label="File", scale=3)
                ag_load = gr.Button("Load", scale=1)
                ag_save = gr.Button("Save", scale=1)
            ag_text = gr.Textbox(lines=24, label="Content (Markdown)")
            ag_file_msg = gr.Markdown()
        with col_goal:
            sg_goal, sg_loads = build_goal_controls(gr, backend, ag_folder, ag_backend)
        with col_exec:
            build_agent_exec_controls(gr, backend, ui=dict(folder=ag_folder, scen=ag_scen, backend=ag_backend,
                                                           live=ag_live, goal=ag_goal, out=ag_out, json=ag_json,
                                                           map=ag_map, sgoal=sg_goal, cp_verdict=cp_verdict,
                                                           cp_comment=cp_comment, cp_btn=cp_btn,
                                                           tk_pause=tk_pause, tk_play=tk_play))
        tk_site.click(lambda g: backend.agent_new_site(g, ""), sg_goal, st_msg)
        tk_afm.click(lambda g: backend.agent_afm_here(g)[0], sg_goal, st_msg)
        st_btn.click(backend.agent_steer, [sg_goal, st_in], [st_msg, st_in])
        st_in.submit(backend.agent_steer, [sg_goal, st_in], [st_msg, st_in])
        gr.Timer(value=5.0, active=True).tick(backend.checkpoint_question, sg_goal, cp_q, show_progress="hidden")
        sg_goal.change(backend.checkpoint_choices, sg_goal, cp_verdict)
        hist_btn.click(backend.agent_history_md, sg_goal, hist_md)
        gr.Timer(value=15.0, active=True).tick(backend.agent_history_md, sg_goal, hist_md, show_progress="hidden")
        ag_btn.click(backend.agent_propose, [ag_folder, ag_scen, ag_backend, ag_live, ag_goal],
                     [ag_out, ag_json, ag_folder, ag_map])
        ag_log_btn.click(backend.agent_log_response, [ag_resp, ag_comment], ag_log_msg)

        def _pick(n, folder, scen, be, live, goal):
            """Append "object <n>" to the goal hint and run the advisor with it ("Use object #" button).

            Args:
                n (float | None): object number from the sample map; None or 0 adds nothing.
                folder (str): session data folder (empty = running session).
                scen (str): scenario name.
                be (str): reasoning backend (one of constants.BACKENDS).
                live (bool): include live readbacks.
                goal (str | None): current goal / hint text.

            Returns:
                tuple: Gradio outputs [ag_goal, ag_out, ag_json, ag_folder, ag_map]: the new goal / hint text (str),
                followed by the four elements returned by agent_propose().
            """
            g = (goal or "").strip()
            g = (g + " ; " if g else "") + (f"object {int(n)}" if n else "")
            return (g,) + tuple(backend.agent_propose(folder, scen, be, live, g))
        ag_pick_btn.click(_pick, [ag_pick, ag_folder, ag_scen, ag_backend, ag_live, ag_goal],
                          [ag_goal, ag_out, ag_json, ag_folder, ag_map])
        ag_load.click(backend.agent_load_file, ag_file, ag_text)
        ag_file.change(backend.agent_load_file, ag_file, ag_text)
        ag_save.click(backend.agent_save_file, [ag_file, ag_text], ag_file_msg)
