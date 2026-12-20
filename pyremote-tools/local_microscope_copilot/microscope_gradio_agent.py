"""
microscope_gradio_agent.py -- "SPM Agent" tab for the copilot GUI (Advisor / Shadow mode, P1).

Proposals only: nothing here executes a microscope action. The operator's response (accept / reject / edit, with a
comment) is logged as training data. The agent's knowledge files (agent/*.md) can be viewed and edited here.

Backends: baseline (deterministic rules), ollama on GPU (VRAM-checked, model unloaded after each answer),
ollama on CPU (slow, keeps the GPU free for gxsm4).
"""
import datetime as dt
import glob
import json
import math
import os
import re
import shutil
import subprocess
import time

import spm_agent as A

HERE = os.path.dirname(os.path.abspath(__file__))
DECISION_LOG = os.path.join(HERE, "gui_outputs", "agent_decisions.jsonl")
VRAM_DEV = "/sys/class/drm/card0/device"
VRAM_LIMIT_MB = 15000          # refuse a GPU run if VRAM in use + model would exceed this
MODEL_VRAM_MB = 9500           # gemma3:12b peak observed 2026-12-07: +9.4 GB

BACKENDS = ["baseline (rules, instant)", "ollama GPU (~25 s)", "ollama CPU (~5 min, GPU stays free)"]


def latest_session_folder():
    """data folder of the most recent *Save in the gxsm event logs (the running session)"""
    best = (0, None)
    for f in glob.glob(os.path.expanduser("~/Ev_*.log")):
        try:
            mt = os.path.getmtime(f)
            if mt < best[0]:
                continue
            out = subprocess.run(["grep", "-a", r"\*Save :", f], capture_output=True, text=True, timeout=30,
                                 errors="replace").stdout.strip().splitlines()
            if out:
                m = re.search(r"\*Save : (\S+)/[^/ ]+ :", out[-1])
                if m and mt > best[0]:
                    best = (mt, m.group(1))
        except Exception:
            continue
    return best[1] or ""


def agent_files():
    fs = ["instructions.md", "memory.md"]
    kd = os.path.join(A.AGENT_DIR, "knowledge")
    fs += ["knowledge/" + os.path.relpath(p, kd) for p in sorted(glob.glob(os.path.join(kd, "*.md")) +
                                                                  glob.glob(os.path.join(kd, "samples", "*.md")))]
    fs += ["scenarios/" + os.path.basename(p) for p in sorted(glob.glob(os.path.join(A.AGENT_DIR, "scenarios", "*.md")))]
    return fs


def scenarios():
    return [os.path.basename(p)[:-3] for p in sorted(glob.glob(os.path.join(A.AGENT_DIR, "scenarios", "*.md")))]


def vram_used_mb():
    try:
        return int(open(os.path.join(VRAM_DEV, "mem_info_vram_used")).read()) // 1048576
    except Exception:
        return None


class AgentGuiMixin:
    """methods used by the SPM Agent tab; mixed into MicroscopeGradioBackend"""

    def agent_propose(self, folder, scenario, backend, use_live, goal):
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
        p = os.path.join(A.AGENT_DIR, name)
        return open(p, encoding="utf-8").read() if os.path.exists(p) else ""

    def agent_save_file(self, name, text):
        if name == "memory.md" or name.startswith("scenarios/") or name == "instructions.md" or \
                (name.startswith("knowledge/") and name.endswith(".md") and ".." not in name) or \
                (name.startswith("goals/") and name.endswith(".md") and ".." not in name):
            p = os.path.join(A.AGENT_DIR, name)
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
                                   placeholder="#3 zoom | #3 afm | #2 avoid  (numbers of the live scan picture)  |  "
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
            g = (goal or "").strip()
            g = (g + " ; " if g else "") + (f"object {int(n)}" if n else "")
            return (g,) + tuple(backend.agent_propose(folder, scen, be, live, g))
        ag_pick_btn.click(_pick, [ag_pick, ag_folder, ag_scen, ag_backend, ag_live, ag_goal],
                          [ag_goal, ag_out, ag_json, ag_folder, ag_map])
        ag_load.click(backend.agent_load_file, ag_file, ag_text)
        ag_file.change(backend.agent_load_file, ag_file, ag_text)
        ag_save.click(backend.agent_save_file, [ag_file, ag_text], ag_file_msg)


# --------------------------------------------------------------------------------------------- GUI restart / quit
class GuiLifecycleMixin:
    """restart (re-exec with the same command line, same PID) or quit the Gradio GUI process"""

    def _gui_busy_reason(self):
        st = getattr(self, "tip_planner_state", {}) or {}
        if st.get("loop_active"):
            return "a Tip Tune Planner loop is active -- stop it first"
        return None

    def gui_restart(self, confirm):
        import sys
        import threading
        if not confirm:
            return "Tick 'Confirm' first."
        busy = self._gui_busy_reason()
        if busy:
            return f"Refused: {busy}."

        def _go():
            time.sleep(1.5)                       # let this reply reach the browser
            os.execv(sys.executable, [sys.executable] + sys.argv)
        threading.Thread(target=_go, daemon=True).start()
        return "Restarting the GUI with the same options... reload this page in about 10-20 s."

    def gui_quit(self, confirm):
        import threading
        if not confirm:
            return "Tick 'Confirm' first."
        busy = self._gui_busy_reason()
        if busy:
            return f"Refused: {busy}."

        def _go():
            time.sleep(1.5)
            os._exit(0)
        threading.Thread(target=_go, daemon=True).start()
        return "GUI is shutting down. Start it again with ./copilot_services.sh start gradio ..."


def build_lifecycle_controls(gr, backend):
    with gr.Accordion("GUI process: restart / quit", open=False):
        gr.Markdown("Restart reloads all code (e.g. after an update) with the same start options "
                    "(HTTPS, host, port, auth). Does not touch gxsm4 or the instrument.")
        with gr.Row():
            lc_confirm = gr.Checkbox(value=False, label="Confirm")
            lc_restart = gr.Button("Restart GUI")
            lc_quit = gr.Button("Quit GUI", variant="stop")
        lc_msg = gr.Markdown()
    lc_restart.click(backend.gui_restart, lc_confirm, lc_msg)
    lc_quit.click(backend.gui_quit, lc_confirm, lc_msg)


# --------------------------------------------------------------------------------------------- plan executor (P2)
APPROACH_TARGET_PA = (50.0, 60.0)     # stop the Z approach in this current window
AFM_SPEED_DEFAULT_A_S = 15.0         # constant-height scan speed: 15 normally fine, 20 fast (operator, 2026-12-11)
AFM_SPEED_SLOW_A_S = 8.0             # very slow: helps in noisy conditions
AFM_SPEED_QUICK_A_S = 20.0           # Z-adjust and test windows (operator workflow 2026-12-12)
AFM_PIXEL_A = 0.125                  # constant-height pixel: 200 A frame -> 1600 px (operator, 2026-12-12)
AFM_STAY_MAX_RANGE_A = 256.0         # stay in the current STM frame for AFM up to this range (<= 2048 px)
AFM_BORDER_FRAC, AFM_BORDER_MIN_A = 0.10, 8.0   # final frame: whole object + a decent border on each side
AFM_ZADJ_FRAC, AFM_ZADJ_MIN_A = 0.6, 30.0       # Z-adjust SLS window: the molecule core only (slow scan = Z steps)
# contact / gap ("junction") between two units (operator 2026-12-14, scan 839 -> SLS 52 x 50 A): the final AFM window is
# centred on the contact and holds the whole contact region incl. both pores, a few A margin, neighbours left out --
# square-ish, ~50 A. Extent of the contact region before the border, clamped to this range:
AFM_JUNCTION_FRAME_A = 160.0        # STM context frame around a contact (operator: 165 A overview, neighbours visible)
AFM_JUNCTION_EXT_A = (30.0, 38.0)  # -> final window 46..54 A incl. the 8 A border
AFM_LEVEL_RAISED_NA = 0.25           # fuzzy level may go up to 0.25 nA at 1 mV (poor contrast, Z responds at 100 pA)
AFM_LEVEL_MAX_BIAS_V = 0.005         # ... only at constant-height AFM bias (~1 mV)
# AFM-mode safety (operator, 2026-12-14): in AFM (constant height: current level > 0 or bias ~1 mV) the agent changes
# back to STM (safe retract as Shift-F3) before any larger frame / range / tip move, any STM scan start, dip or coarse
# move. Inside an AFM plan, SLS windows and tip moves up to AFM_MOVE_OK_A stay in AFM (same object).
AFM_DETECT_BIAS_V = 0.02             # |bias| below this = constant-height AFM bias
AFM_MOVE_OK_A = 30.0                 # frame / tip moves up to this stay in AFM inside an AFM plan
AFM_HERE_MAX_FEATURES = 6            # 'AFM here' plan: windows over at most this many features in the frame
APPROACH_ABORT_PA = 80.0              # retract immediately above this (current-level protection is 100 pA)
APPROACH_STEP_PM = 10.0               # Z step per increment
APPROACH_MAX_PM = 300.0               # never lower Z by more than this in one approach run
# operator 2026-12-14: stop Z down when a few PEAK current readings exceed ~70 pA. The RPSPMC monitor reads low (factor
# ~2-3: 30 pA shown while gxsm showed ~80 pA; 2-5 pA at a 10 pA setpoint) -> scaled by a gain calibrated at the AFM-mode
# step (STM feedback on: real current = setpoint). Absolute floor: never below the Shift-F4 start - APPROACH_MAX_PM, also
# over repeated runs (12-14: a stopped approach was clicked again and went 300 pm deeper, the 0.1 nA limiter held it).
APPROACH_PEAK_PA, APPROACH_PEAK_N = 70.0, 3
AFM_Q_EVERY_ROWS = 25                 # live far/close/good judgement of the dF image every N new rows (pico-pilot rule)
# Auto Z by image (operator 2026-12-14: "watch only a few lines, just enough to judge, lower Z and repeat"; the 2022
# pico-pilot Z rule): far -> Z down a step, close -> back up by half the step (reversal halves it), good or a step
# below the minimum -> done. Judged on the rows since the last Z change only. Limits: AUTOZ_MAX_DOWN_A below the Z at
# switch-on, and never below the approach floor (Shift-F4 start - APPROACH_MAX_PM).
AUTOZ_STEP_A, AUTOZ_MIN_STEP_A, AUTOZ_MAX_DOWN_A = 0.3, 0.1, 1.9
# operator 2026-12-14: no good contrast while the current limit is hit -> allow more current, up to 0.3 nA (Z down
# would not help: the limiter holds Z). Limit 'hit' = Z lifted above the set height on >= this share of the judged rows.
AUTOZ_LEVEL_STEP_NA, AUTOZ_LEVEL_MAX_NA, AUTOZ_LIMIT_FRAC = 0.1, 0.3, 0.02
# AFM hold (operator 2026-12-14: "keep monitoring during AFM -- Z drift / creep; Z or the limit need fine 1 pm live
# re-adjustments for longer scans"): keep the background dF (bare substrate, features excluded) at its reference by
# 1 pm Z ref steps; limiter starting to lift -> 1 pm up. Limits: HOLD_MAX_PM in total, then stop + warn.
HOLD_EVERY_ROWS, HOLD_REF_ROWS, HOLD_STEP_PM, HOLD_MAX_STEPS = 5, 10, 1.0, 3
HOLD_DF_THR_HZ, HOLD_MAX_PM = 0.03, 50.0
I_MON_GAIN_DEFAULT, I_MON_GAIN_RANGE = 2.6, (1.0, 8.0)


class AgentExecutorMixin:
    """Step-by-step execution of agent plans through the existing gates (control level, arm, operation lock).
    Level-1 steps can run on auto-confirm; Level-2 steps (AFM mode, Z approach, slow scan) always need a click."""

    # ---- small helpers ----
    def _ag_get(self, ref):
        if self.runner.dry_run:
            return None
        return float(self.runner.connect().get(ref))

    def _ag_set(self, ref, value):
        rec = self.runner.set_parameter(ref, value)
        return {ref: value, "status": getattr(rec, "status", "?")}

    def _ag_live_current_pA(self, n=40, dt_s=0.05):
        import spm_observers as O
        if self.runner.dry_run:
            return None, None
        st = O.live_state(n=n, dt_s=dt_s)
        return st.get("current_pA"), st

    # ---- plan builders ----
    def agent_plan(self, kind, step_A, margin_frac=0.25, range_A=None, center=None, goal=None):
        """center/goal given (e.g. the CO-pick AFM test): plan on that position instead of the last proposal"""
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
        if not refined or refined.get("shift_A", 0) < 1.0:
            return ""
        return (f"\n\nAFM target refined on {refined['scan']}: moved {refined['shift_A']:.0f} A to "
                f"({refined['xy'][0]:.0f}, {refined['xy'][1]:.0f}) A, the densest ribbon packing, on a molecule core"
                + ("" if refined.get("orig_on_molecule") else " (the candidate point was on bare substrate)") + ".")

    def _ag_refine_afm_target(self, center, ext, goal):
        """AFM target + SLS windows on the ribbons of the newest saved STM image that holds the target (the last
        zoom), not on the candidate's centre of mass (P137, 2026-12-17). File read only (no live PySHM). None ->
        keep the candidate point."""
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
            r = O.afm_target_refine(R.load_scan(best[1], best[2]), center, ext)
            if r and _goal_ok(goal):
                import spm_goals as G
                G.ledger_add(goal, {"kind": "afm_target_refined", "from_xy": list(center), **r})
            return r
        except Exception as e:
            print("afm target refine failed:", e)
            return None

    def _ag_afm_stay_frame(self, center, ext):
        """AFM inside the current STM frame (operator 2026-12-12: do not move, keep the context) when the frame holds
        the object + border and is small enough for the AFM pixel (<= AFM_STAY_MAX_RANGE_A). None -> new frame."""
        if self.runner.dry_run:
            return None
        try:
            from microscope_coordinates import ScanGeometry
            S = self.runner._scan_settings(0)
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
        """the AFM target is a goal pair candidate (its xy = the contact / seam) -> extent of the contact region:
        across = spacing + one unit width (both units' near halves), along = overlap; clamped to AFM_JUNCTION_EXT_A.
        None if the target is no pair candidate."""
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
        """the operator's constant-height sequence in SLS windows: AFM pixel -> tip on molecule -> AFM mode -> Z
        approach -> (1) Z-adjust window over the molecule core, 20 A/s -> (2) test: object + border, 20 A/s ->
        (3) final image of that window, 15 A/s, same Z"""
        border = max(AFM_BORDER_MIN_A, AFM_BORDER_FRAC * ext)
        fw = ext + 2.0 * border
        zw = min(fw, max(AFM_ZADJ_MIN_A, AFM_ZADJ_FRAC * ext))
        npx = int(round(frame["range_A"] / AFM_PIXEL_A))
        t = lambda w, v: self._ag_afm_minutes(w, w, v)
        P = [{"title": f"AFM pixel: keep the {frame['range_A']:.0f} A frame, {npx} px ({AFM_PIXEL_A} A/px) -- the STM "
                       "image stays as context", "level": 1, "auto": True, "fn": self._ag_step_afm_pixels},
             {"title": f"Stop scan and move the tip onto the molecule ({center[0]:.0f}, {center[1]:.0f}) A", "level": 1,
              "auto": True, "fn": lambda c=center: self._ag_step_tip_to_target(c)},
             {"title": "AFM mode (as Shift-F4 / sf4.py, agent copy): Z ref = averaged Z, fast-return 3, bias 1 mV, "
                       "current-level 0.1 nA (0.25 nA via the follow-up when needed)", "level": 2, "auto": False,
              "fn": self._ag_step_afm_mode},
             {"title": f"Lower Z in {APPROACH_STEP_PM:.0f} pm steps until {APPROACH_PEAK_N} peak current readings > "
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

    def _ag_publish(self):
        """executor status -> goal state, so the chat models know what is planned, done and waiting (no guessing)"""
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
        """why the executor does not run this step by itself (None = it would)"""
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
        pl = getattr(self, "_agent_plan", None)
        if not pl or pl["next"] >= len(pl["steps"]):
            return "Nothing to execute.", self._ag_plan_md()
        msgs = []
        while pl["next"] < len(pl["steps"]):
            st = pl["steps"][pl["next"]]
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
            ok = not (isinstance(res, dict) and (res.get("error") or res.get("blocked") or res.get("stop")))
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
        """auto-capable step? 'dip' steps only with the separate 'auto-approve fine-tune dips' switch"""
        a = step.get("auto")
        if a == "xy":                                    # hyperjump steps: only with the hard 'allow XY coarse' box
            return bool(getattr(self, "_ag_allow_xy", False))
        return bool(getattr(self, "_ag_dip_auto", False)) if a == "dip" else bool(a)

    def agent_set_dip_auto(self, on):
        self._ag_dip_auto = bool(on)
        return ("**Auto-approve fine-tune dips ON:** agent dips up to "
                f"{__import__('spm_goals').DIP_RULES['auto_max_A']:.0f} A at 0 V run without a click (still needs Arm "
                "+ auto-confirm). Deeper dips always wait for you." if on else "Auto-approve fine-tune dips off.")

    # ---- curiosity detours (operator setting per goal, stored in the goal state) ----
    def goal_set_curiosity(self, goal, mode, max_per_day, max_min):
        import spm_goals as G
        if not _goal_ok(goal):
            return "Curiosity: choose a goal first."
        try:
            cfg = G.set_curiosity(goal, mode or "off", max_per_day if max_per_day not in (None, "") else None,
                                  max_min if max_min not in (None, "") else None)
        except Exception as e:
            return f"Curiosity: {e}"
        self._ag_goal_cache = None
        return self._curiosity_line(cfg)

    def goal_curiosity_ui(self, goal):
        import gradio as gr
        import spm_goals as G
        if not _goal_ok(goal):
            return gr.update(), gr.update(), gr.update(), ""
        cfg = G.curiosity_cfg(goal)
        return (gr.update(value=cfg["mode"]), gr.update(value=cfg["max_per_day"]), gr.update(value=cfg["max_min"]),
                self._curiosity_line(cfg))

    @staticmethod
    def _curiosity_line(cfg):
        if cfg["mode"] == "off":
            return "Curiosity off: the plan stays on the goal."
        return (f"**Curiosity {cfg['mode']}:** {cfg['today']}/{cfg['max_per_day']} detours in the last 24 h, "
                f"max {cfg['max_min']:.0f} min each; then back to the plan step.")

    # ---- start / continue plan (one button) ----
    def agent_play(self, goal, folder):
        """Start / continue plan: arm + auto-confirm + auto fine-tune dips + watch + continue, then carry on from where
        things stand: a running scan -> continue when it ends; a pending plan step -> execute it; nothing pending -> plan
        the goal's next step and start it. Returns the new checkbox values + message + plan."""
        self._ag_armed = self._ag_auto = self._ag_dip_auto = self._ag_watch_on = True
        self._ag_sgoal = goal
        self._ag_live_state().pop("user_stopped", None)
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
        """the plan's open operator question (or a short 'none') -- for the answer row next to 'Your response'"""
        if not _goal_ok(goal):
            return "_Plan question: no goal chosen._"
        self._ag_goal_step_cached(goal)
        ask = getattr(self, "_ag_goal_ask", None)
        return (f"Goal **{goal}** -- " + (f"**the plan asks you:** {ask.split(' -> ')[0]}" if ask else
                                          "_no plan question pending._"))

    def checkpoint_choices(self, goal):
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
        """answer the plan's operator checkpoint in one click: record the verdict on the waiting candidate, then
        Start / continue plan. Same return as agent_play (checkbox values, message, plan)."""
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
        for that. Nothing is sent to the microscope here."""
        self._ag_armed = self._ag_auto = self._ag_dip_auto = False
        if (getattr(self, "_ag_autoz", None) or {}).get("on"):
            self._ag_autoz["on"] = False                             # operator takes over: no more Z steps
        if (getattr(self, "_ag_hold", None) or {}).get("on"):
            self._ag_hold["on"] = False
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
        """what the agent did and why, and why it waits -- from the goal ledger (newest first)"""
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

    def agent_steer(self, goal, text):
        """one entry to steer the agent. '#3 zoom [len]' / '#3 afm' / '#3 avoid' (numbers of the live scan picture),
        'P75 zoom|afm|focus', 'zoom x y [len]', 'afm x y' (world A); anything else = advice for the planner"""
        import re
        import spm_goals as G
        t = (text or "").strip()
        if not t:
            return "Type a command or advice first.", text
        if not _goal_ok(goal):
            return "Choose a goal first (Job planning).", text
        self._ag_goal_cache = None
        low = t.lower()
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

    # ---- tip fine tune (goal plan step 'tip_tune') ----
    def agent_plan_tip_tune(self, goal, folder=None):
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
              "fn": lambda r=ramp: self._ag_step_exec_dip(r)},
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
        """the tip changed between scans: re-measure it on clean terrace far from every candidate, no dip"""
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

    # ---- CO pick: scan for a CO pickup with the settings of procedures/co_tip.md (hard limits in code) ----
    def agent_plan_co_pick(self, goal, folder=None):
        """plan step get_co_tip: one pickup scan on clean ground far from the candidates, with bias / current / speed /
        frame from the ```co_pick block of co_tip.md (the goal's substrate section wins). Hard limits (|bias| 20..400
        mV, current <= 50 pA, speed 10..700 A/s) are checked here: out of range -> no plan. After the scan the plan
        comes back here (next pickup scan) until the operator ticks 'CO tip on now'; after scans_before_asking scans
        it asks the operator instead."""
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
        site = G.choose_dip_site(goal, folder, depth_A=1.0)          # clean ground, >= 300 A from the candidates
        if site.get("error"):
            return f"**CO pick: no clean area found.** {site['error']}", self._ag_plan_md()
        xy, rng = site["site_xy_A"], float(P["range_A"])
        pts = int(round(rng / float(P["pixel_A"])))
        bias_V, cur_nA, spd = float(P["bias_mV"]) / 1000.0, float(P["current_pA"]) / 1000.0, float(P["speed_A_s"])
        n = int(cp.get("n") or 0) + 1
        tline = 2 * rng / spd
        steps = [{"title": "Stop scan (if running)", "level": 1, "auto": True, "fn": self._ag_step_stop},
                 {"title": f"Frame centre -> clean area ({xy[0]:.0f}, {xy[1]:.0f}) A "
                           f"({site['spacing']['dist_candidate_A']:.0f} A from the nearest candidate)",
                  "level": 1, "auto": True, "fn": lambda w=xy, r=rng: self._ag_step_offset(w, r)},
                 {"title": f"Scan geometry {rng:.0f} A, {pts} px ({float(P['pixel_A']):.2f} A/px), {spd:.0f} A/s "
                           f"(~{pts * tline / 60:.0f} min)", "level": 1, "auto": True,
                  "fn": lambda r=rng, p=pts, v=spd: self._ag_step_geometry(r, p, v)},
                 {"title": f"Gap for CO pickup: bias {P['bias_mV']:.0f} mV, current {P['current_pA']:.1f} pA "
                           f"(co_tip.md; limits |20..400| mV, <= 50 pA)", "level": 1, "auto": True,
                  "fn": lambda b=bias_V, c=cur_nA: self._ag_step_co_gap(b, c)},
                 {"title": f"Start CO pickup scan {n}/{nmax} -- watch for a halo on the CO spots, then type 'co on' "
                           "(Steer)", "level": 1, "auto": True,
                  "fn": lambda g=goal: (G.co_pick_scan_started(g), self._ag_step_start())[1]}]
        self._agent_plan = {"kind": "co_pick", "goal": goal, "next": 0, "log": [], "target": xy, "steps": steps}
        return (f"**CO pick scan {n}/{nmax}** with {src}: {P['bias_mV']:.0f} mV / {P['current_pA']:.1f} pA, "
                f"{spd:.0f} A/s, {rng:.0f} A frame on clean ground. When the CO spots show a halo type **co on** in *Steer the agent*.",
                self._ag_plan_md())

    def _ag_plan_co_afm_test(self, goal, folder, rule, done):
        """CO pick rule 'afm_test [x Hz]' (operator, 2026-12-11): no clear CO halo for a while and a good tip -> short
        constant-height AFM test over a homogeneous (non-spotty) molecule on clean flat ground; bond contrast = CO tip.
        Only with base dF at the reference gap better than -x Hz and a stable tip. Returns (msg, plan md) or None
        (skipped, reason in self._ag_afm_test_skip; the pickup scans go on). The AFM steps are Level 2 (your clicks)."""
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
        """CO pick rule 'tip_tune <d> A at <b> mV' or 'pulse <V> V': reconfigure the apex on clean ground (also when base
        dF is good), then the next pickup scan follows in the same plan. Not a tip-quality episode: the tip state is
        not set to 'tuning'. Dips deeper than 7 A and pulses above |2 V| wait for your click; hard limits 20 A / 4 V."""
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
            out = self._ag_step_exec_dip(r)
            if not out.get("error"):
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

    def _ag_step_co_scan(self, goal, xy):
        """one CO pickup scan at xy with the co_tip.md settings (+ rule gap changes), hard limits checked"""
        import spm_goals as G
        import spm_scan_policy as SP
        P, _ = G.co_pick_params(goal)
        P.update(G.co_pick_count(goal).get("gap") or {})
        bad = SP.check_co_pick(P)
        if bad:
            return {"error": "hard limit: " + "; ".join(bad)}
        rng = float(P["range_A"])
        pts = int(round(rng / float(P["pixel_A"])))
        out = {"offset": self._ag_step_offset(xy, rng)}
        if out["offset"].get("error"):
            return out["offset"]
        g = self._ag_step_geometry(rng, pts, float(P["speed_A_s"]))
        if g.get("error"):
            return g
        gap = self._ag_step_co_gap(float(P["bias_mV"]) / 1000.0, float(P["current_pA"]) / 1000.0)
        if gap.get("error"):
            return gap
        G.co_pick_scan_started(goal)
        out.update(geometry=g, gap=gap, start=self._ag_step_start())
        return out

    def _ag_step_co_gap(self, bias_V, current_nA):
        import spm_scan_policy as SP
        L = SP.CO_PICK_LIMITS                         # re-checked right before sending (hard limits)
        if not (L["bias_mV_abs"][0] <= abs(bias_V) * 1000 <= L["bias_mV_abs"][1]) or \
                not (L["current_pA"][0] <= current_nA * 1000 <= L["current_pA"][1]):
            return {"error": f"CO gap {bias_V * 1000:.0f} mV / {current_nA * 1000:.1f} pA outside the hard limits"}
        out = {}
        out.update(self._ag_set("dsp-fbs-mx0-current-set", round(current_nA, 5)))
        out.update(self._ag_set("dsp-fbs-bias", round(bias_V, 4)))
        return out

    # ---- hyperjump (coarse relocation to pristine area) -- operator procedure, taught step by step ----
    HJ_Z_REF_A = 800.0           # Z-position reference for the safe retract (operator, 2026-12-08)
    HJ_MIN_RISE_A = 1200.0       # it must be at least this far above the current Z, else stop

    def agent_plan_hyperjump(self, goal=None):
        """operator procedure (2026-12-08), part 1: a) stop scan, b) Z-position reference ~+800 A (>= +1200 A above the
        current Z; if not possible or out of range: stop), c) current level = current setpoint (gxsm
        set_current_level_zcontrol) to force Z up to the reference, d) verify Z went up. The coarse move itself and
        the re-approach are NOT taught yet -- the plan ends before them. Every instrument step needs a click."""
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

    HJ_THV_URL = "http://192.168.40.10/"

    def _hj_steps(self):
        """number of coarse steps per hyperjump: GUI option, 1..10, default 2 (direction -2 = -Y, fixed for now)"""
        try:
            n = int(getattr(self, "_ag_hj_steps", self.HJ_STEPS) or self.HJ_STEPS)
        except (TypeError, ValueError):
            n = self.HJ_STEPS
        return max(1, min(10, n))
    HJ_STEPS = 2                 # 'do coarse START -2 2 80.0 1000.0' (operator: usually 2 coarse steps)

    def _ag_step_hj_coarse(self):
        guard = None if self.runner.dry_run else self._ag_stm_guard("XY coarse move (hyperjump)", force=True)
        if guard and guard.get("stop"):
            return guard
        return self._ag_step_hj_coarse_go()

    def _ag_step_hj_coarse_go(self):
        """operator's coarse hyperjump (2026-12-08), exactly these THV5 requests:
             (1) coarse?v0=80&p0=1000000&a0=1&c0=0        preset
             (2) coarse?v=80&p0=1000&a0=Y&c0=-N&bs=0      start: direction -2 (= -Y), N steps, 80 V, 1000 us/step
             (3) coarse?v=0&p0=0&a0=Y&c0=0&bs=0           stop
        ONLY with the tip high up (the steps are too fast for the feedback): checks current level > 0, Z at the
        retract reference and no tunnel current before sending anything."""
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
        r = self._ag_fresh_site(goal, None, "hyperjump by the agent (XY coarse motion)")
        if r.get("ok"):
            import spm_goals as G
            G.discussion_add(goal, "system", f"(agent) Hyperjump done: {r['msg']}")
        return r

    def _ag_fresh_site(self, goal, start_scan, label, start_t=None):
        """new coarse site = cleared map memory: frames, candidates, hazards of earlier sites no longer count for
        navigation / targets (kept in the record); pending operator targets are left behind; the plan restarts at its
        first (mapping) step; a pending executor plan of the old site is dropped; the first map is at offset 0,0 and a
        level check follows (new site). Used by the agent's hyperjump and by the operator after a manual coarse move."""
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
        """background: outline map of all scan frames of the closed site [t0, t1) with the candidates / operator
        targets found there -> <data folder>/SiteMap-<first>-<last>.png (spm_site_map); ledger 'site_map' + discussion
        note. Reads scan headers only (no PySHM, no instrument access)."""
        import threading
        folder = getattr(self, "_ag_folder", None) or latest_session_folder()
        if not folder or not os.path.isdir(folder):
            return

        def _go():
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
        """logged XY coarse move (HVC tool or another source, 'CoarseMove' lines in the gxsm event log, since
        2026-12-13) after the current site start -> new site from the move time, automatically. Z-only moves
        (approach / retract) keep the site. The agent's own hyperjump sets its site itself. Returns a message or None."""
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

    def agent_new_site(self, goal, text=""):
        """operator: 'a coarse move was done (manual or auto) -- continue with a cleared map memory'"""
        import spm_goals as G
        scan = (text or "").strip() or None
        r = self._ag_fresh_site(goal, scan, "coarse move (operator)")
        if not r.get("ok"):
            return f"**New site not set:** {r.get('error') or r.get('note')}"
        G.discussion_add(goal, "operator", f"(coarse move) {r['msg']} -- map memory cleared, plan restarts with mapping")
        return (f"**New site: {r['msg']}.** Map memory cleared (old frames, candidates, hazards, targets no longer "
                "count; kept in the record). The plan restarts with mapping: first map at offset 0,0, level check "
                "first. Press **Start / continue plan**.")

    def _ag_z_now_A(self):
        """Z in GXSM's convention (dsp-adv-dsp-zpos-mon, A; + = up, as for the Z-position reference) and the Z range.
        NOT the monitor-block Z: its sign is opposite (monitor +394 A while GXSM showed -418 A, 2026-12-08)."""
        import spm_scan_watch as W
        z = self._ag_get("dsp-adv-dsp-zpos-mon")
        m = W.read_monitors(W.z_piezo_A_per_V())
        zmax_A = abs(W.Z_RANGE_V * (m["z_A"] / m["z_V"])) if m["z_V"] else None
        return z, zmax_A

    def _ag_step_hj_check(self):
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
        if self.runner.dry_run:
            return {"dry_run": True}
        cs = self._ag_get("dsp-fbs-mx0-current-set")
        return self._ag_set("dsp-fbs-mx0-current-level", cs)

    def _ag_step_hj_verify_up(self):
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

    def _ag_step_tip_to_world(self, wxy):
        from microscope_coordinates import ScanGeometry
        self.runner.call_gxsm("stopscan", name="agent_stop_before_dip_move")
        if self.runner.dry_run:
            return {"dry_run": True}
        guard = self._ag_stm_guard("tip move to a dip site", force=True)
        if guard and guard.get("stop"):
            return guard
        geo = ScanGeometry.from_settings(self.runner._scan_settings(0))
        loc = geo.world_to_local(*wxy)
        S = self.runner._scan_settings(0)
        hx, hy = float(S.get("RangeX")) / 2, float(S.get("RangeY")) / 2
        if abs(loc.x_A) > hx - 10 or abs(loc.y_A) > hy - 10:
            return {"error": f"dip site is outside the current frame (local {loc.x_A:.0f}, {loc.y_A:.0f} A) -- "
                             f"the frame changed since the site was chosen; plan again"}
        busy = self.scan_is_busy_report()
        if busy.get("busy"):
            time.sleep(2.0)
            if self.scan_is_busy_report().get("busy"):
                return {"stop": "scan/GVP still busy"}
        rec = self.runner.move_to_scan_xy_fields_verified(float(loc.x_A), float(loc.y_A))
        return {"moved_to_local": [round(loc.x_A, 1), round(loc.y_A, 1)],
                "status": getattr(rec, "status", rec if isinstance(rec, dict) else "?")}

    def _ag_step_exec_dip(self, ramp_s):
        import spm_goals as G
        guard = None if self.runner.dry_run else self._ag_stm_guard("Z-dip (GVP)", force=True)
        if guard and guard.get("stop"):
            return guard
        wait = min(float(self.controller_default("gvp_defaults.execute_wait_max_s", 300.0)),
                   max(float(self.controller_default("gvp_defaults.execute_wait_min_s", 180.0)), 2.0 * ramp_s + 60.0))
        fig, rep = self.execute_loaded_gvp_with_plot(self.safety_limits()["gvp_execute_extra_confirmation"], wait,
                                                     arm=True)
        if isinstance(rep, dict) and (rep.get("error") or rep.get("blocked") or rep.get("cancelled")):
            return {"error": "dip not executed: " + json.dumps(rep, default=str)[:200]}
        site = getattr(self, "_ag_dip_site", None)
        an = (rep or {}).get("analysis") if isinstance(rep, dict) else None
        if site:
            G.record_tip_dip(site["goal"], site, an or "executed")
            G.discussion_add(site["goal"], "system", f"(agent) Z-dip {site['depth_A']:.0f} A at 0 V executed at "
                                                     f"({site['site_xy_A'][0]:.0f}, {site['site_xy_A'][1]:.0f}) A")
        return {"executed": True, "analysis": an}

    def _ag_step_remeasure(self, wxy, rng=250.0, pts=None):
        import spm_scan_policy as SP
        pol = SP.scan_setup(rng, None, mode="stm")
        r = self._ag_step_offset(wxy, pol["range_A"])
        if r.get("error"):
            return r
        g = self._ag_step_geometry(pol["range_A"], pol["points"], pol["speed_A_s"])
        if g.get("error"):
            return g
        for ref, v in (("dsp-fbs-bias", 0.1), ("dsp-fbs-mx0-current-set", 0.01)):    # reference gap 100 mV / 10 pA
            self._ag_set(ref, v)
        s = self._ag_step_start()
        return {"offset": r, "geometry": g, "start": s}

    def _ag_stm_safe_raw(self):
        """the safe retract itself (as Shift-F3 / sf3.py): stop scan, Z ref = Z + 2 A, fast-return 1, 10 pA, 100 mV,
        current-level 0, 350 A/s. Call inside a microscope operation (no lock taken here)."""
        if (getattr(self, "_ag_autoz", None) or {}).get("on"):
            self._ag_autoz["on"] = False                             # back to STM: auto Z ends
        if (getattr(self, "_ag_hold", None) or {}).get("on"):
            self._ag_hold["on"] = False
        out = {}
        try:
            self.runner.call_gxsm("stopscan", name="agent_abort_stopscan")
        except Exception as e:
            out["stopscan"] = str(e)
        z = self._ag_get("dsp-adv-dsp-zpos-mon")
        if z is not None:
            out.update(self._ag_set("dsp-adv-dsp-zpos-ref", round(z + 2.0, 2)))
        for ref, v in (("dsp-adv-scan-fast-return", 1), ("dsp-fbs-mx0-current-set", 0.01), ("dsp-fbs-bias", 0.1),
                       ("dsp-fbs-mx0-current-level", 0.0), ("dsp-fbs-scan-speed-scan", 350)):
            out.update(self._ag_set(ref, v))
        if getattr(self, "_ag_scanwatch", None) is not None:
            self._ag_scanwatch.afm_mode = False
        self._ag_afm_sls = None              # the next STM start clears the SLS window again (scan sanity)
        return out

    def _ag_afm_state(self):
        """instrument mode from the live settings: AFM (constant height) = current level > 0 or |bias| < 20 mV.
        None in dry-run; {'error'} if not readable."""
        if self.runner.dry_run:
            return None
        try:
            lvl = float(self._ag_get("dsp-fbs-mx0-current-level") or 0.0)
            b = float(self._ag_get("dsp-fbs-bias"))
        except Exception as e:
            return {"error": str(e)[:120]}
        return {"afm": lvl > 1e-6 or abs(b) < AFM_DETECT_BIAS_V, "level_nA": round(lvl, 4), "bias_mV": round(b * 1e3, 2)}

    def _ag_stm_guard(self, what, move_A=None, range_change=False, force=False):
        """safety (operator, 2026-12-14): before a larger frame / range / tip move, an STM scan start, a dip or a coarse
        move the instrument must be in STM. In AFM mode -> safe retract to STM first (logged), then the step goes on.
        Inside an AFM plan small moves (<= AFM_MOVE_OK_A, same range) stay in AFM. Returns None (go on),
        {'afm_to_stm': ...} (switched, go on) or {'stop': ...} (do not do the step)."""
        s = self._ag_afm_state()
        if s is None or (not s.get("error") and not s["afm"]):
            return None
        if s.get("error"):
            return {"stop": f"STM/AFM mode not readable ({s['error']}) -- not doing: {what}"}
        pl = getattr(self, "_agent_plan", None) or {}
        if not force and not range_change and (move_A is None or move_A <= AFM_MOVE_OK_A) \
                and pl.get("kind") in ("afm", "afm_here"):
            return None
        res = self._ag_stm_safe_raw()
        time.sleep(2.0)                                     # feedback settles at 100 mV / 10 pA
        s2 = self._ag_afm_state() or {}
        rec = {"kind": "afm_to_stm", "why": what, "move_A": move_A, "before": s, "after": s2, "set": res}
        self._ag_ledger(rec)
        if pl.get("log") is not None:
            pl["log"].append(f"{time.strftime('%H:%M:%S')} AFM -> STM before: {what} (was {s['bias_mV']} mV, "
                             f"level {s['level_nA']} nA)")
        if s2.get("error") or s2.get("afm"):
            return {"stop": f"switched to STM before '{what}', but the mode still reads {s2} -- check GXSM"}
        return {"afm_to_stm": f"{what}: was AFM ({s['bias_mV']} mV, level {s['level_nA']} nA) -> STM 100 mV / 10 pA"}

    def _ag_cur_frame(self):
        S = self.runner._scan_settings(0)
        return (float(S.get("OffsetX") or 0.0), float(S.get("OffsetY") or 0.0), float(S.get("RangeX") or 0.0), S)

    # ---- 'AFM here': keep the operator's AFM mode and location (operator, 2026-12-14) ----
    def agent_afm_here(self, goal):
        """on request: keep the current AFM mode (the operator's bias, current level, Z ref, pixel) and stay at this
        frame: rescan the operator's SLS window and image the features of interest inside the frame in SLS windows,
        same Z. Z tuning with the follow-up buttons (closer / slow / level). Every step needs a click (Level 2); after
        the plan the agent waits (no automatic move away). Anything larger switches back to STM first."""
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
        self._ag_ledger({"kind": "agent_plan", "plan": "afm_here", "steps": [x["title"] for x in P],
                         "mode": s, "frame": [ox, oy, rng], "sls": win}, goal=goal)
        nf = "" if feats else (" No goal candidate / target lies inside this frame -- give one with 'afm x y [len]' "
                               "or a live number, or just rescan your window.")
        return (f"**AFM here:** plan with {len(P)} steps at this location, your AFM settings kept. Each step needs "
                f"your click; afterwards the agent waits here. Anything that moves the frame, changes the range or "
                f"starts an STM scan switches back to STM first.{nf}", self._ag_plan_md())

    def _ag_afm_here_add(self, goal, xy, L, label, wh=None):
        """steer 'afm x y [len]' / '#n afm' while in AFM mode and the point lies in the current frame: add an SLS
        window over it to the 'AFM here' plan (built first if needed). None = not applicable (normal AFM request)."""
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

    def _ag_step_afm_keep(self):
        s = self._ag_afm_state() or {}
        if s.get("error") or not s.get("afm"):
            return {"stop": f"not in AFM mode any more ({s})"}
        z = self._ag_get("dsp-adv-dsp-zpos-ref")
        if getattr(self, "_ag_scanwatch", None) is not None:
            self._ag_scanwatch.afm_mode = True
        if self._agent_plan is not None:
            self._agent_plan["z_start"] = z
        win = self.active_sls_window() if hasattr(self, "active_sls_window") else None
        self._ag_afm_sls = dict(win, stage="operator") if win else None
        return dict(s, z_ref_A=z, sls=win)

    def _ag_step_afm_rescan(self, speed_A_s):
        self.runner.call_gxsm("stopscan", name="agent_stop_before_rescan")
        time.sleep(1.0)
        out = self._ag_set("dsp-fbs-scan-speed-scan", float(speed_A_s))
        out.update(self._ag_step_start(keep_sls=True))
        return out

    def agent_abort_to_stm(self, arm):
        """safe retract, as Shift-F3 / sf3.py: Z ref = Z + 2 A, fast-return 1, 10 pA, 100 mV, current-level 0, 350 A/s"""
        cancelled = self.require_arm(arm, "abort to STM")
        if cancelled:
            return "CANCELLED: tick 'Arm agent actions'.", self._ag_plan_md()
        res = self.run_microscope_operation("agent: abort to STM", self._ag_stm_safe_raw, blocking=True)
        pl = getattr(self, "_agent_plan", None)
        if pl:
            pl["log"].append(f"{time.strftime('%H:%M:%S')} ABORT -> STM: {json.dumps(res, default=str)[:200]}")
            pl["next"] = len(pl["steps"])
        return f"Aborted, back to STM mode: {json.dumps(res, default=str)[:300]}", self._ag_plan_md()

    def agent_followup(self, which, arm):
        """after the first constant-height pass: 'slow' = rescan at 8 A/s (noise), 'closer' = Z 15 pm closer,
        'level' = raise the AFM current level (fuzzy level, safety lift) 0.1 -> 0.25 nA at ~1 mV (operator, 2026-12-11:
        when the contrast is poor and Z already starts responding as 100 pA is reached)"""
        blocked = self.require_control_level(2, "agent follow-up") or self.require_arm(arm, "agent follow-up")
        if blocked:
            return json.dumps(blocked), self._ag_plan_md()
        def _do():
            global AFM_CURRENT_LEVEL_PA
            if which == "level":
                b = self._ag_get("dsp-fbs-bias")
                if b is None:
                    return {"dry_run": True}
                if abs(b) > AFM_LEVEL_MAX_BIAS_V:
                    return {"stop": f"bias {b * 1000:.1f} mV: the 0.25 nA level is only for constant-height AFM at ~1 mV"}
                r = self._ag_set("dsp-fbs-mx0-current-level", AFM_LEVEL_RAISED_NA)
                AFM_CURRENT_LEVEL_PA = AFM_LEVEL_RAISED_NA * 1000.0
                return r
            if which == "slow":
                self.runner.call_gxsm("stopscan", name="agent_stop_for_slow")
                r = self._ag_set("dsp-fbs-scan-speed-scan", AFM_SPEED_SLOW_A_S)
                chk = self._ag_scan_sanity(keep_sls=getattr(self, "_ag_afm_sls", None) is not None)
                if chk.get("stop"):
                    return chk
                self.runner.call_gxsm("startscan", name="agent_start_slow")
                return dict(r, started=True)
            z = self._ag_get("dsp-adv-dsp-zpos-ref")
            g = float((getattr(self, "_agent_plan", None) or {}).get("i_gain") or I_MON_GAIN_DEFAULT)
            v = [x * g for x in self._ag_current_samples(40, 0.02)]
            npk = sum(1 for x in v if x > APPROACH_PEAK_PA + 15)
            if npk >= APPROACH_PEAK_N:
                return {"stop": f"{npk} current peaks > {APPROACH_PEAK_PA + 15:.0f} pA (monitor x{g:.2f}) -- not going "
                                "closer"}
            if z is None:
                return {"dry_run": True}
            return self._ag_set("dsp-adv-dsp-zpos-ref", round(z - 0.15, 3))
        res = self.run_microscope_operation("agent: follow-up " + which, _do)
        pl = getattr(self, "_agent_plan", None)
        if pl:
            pl["log"].append(f"{time.strftime('%H:%M:%S')} follow-up {which}: {json.dumps(res, default=str)[:200]}")
        return json.dumps(res, default=str)[:400], self._ag_plan_md()

    # ---- steps ----
    def _ag_step_stop(self):
        rec = self.runner.call_gxsm("stopscan", name="agent_stopscan")
        return {"status": rec.status}

    def _ag_step_offset(self, center, rng):
        fit = self.nav.scan_frame_fits_reachable_area(center[0], center[1], rng)
        if not fit.get("fits", True):
            return {"error": "frame would leave the reachable XY area: " + fit.get("reason", "")}
        guard = None
        if not self.runner.dry_run:
            ox, oy, r0, _ = self._ag_cur_frame()
            guard = self._ag_stm_guard(f"frame move to ({center[0]:.0f}, {center[1]:.0f}) A",
                                       move_A=math.hypot(center[0] - ox, center[1] - oy),
                                       range_change=r0 > 0 and abs(rng - r0) > 0.05 * r0)
            if guard and guard.get("stop"):
                return guard
        x = self.runner.set_parameter("OffsetX", float(center[0]))
        y = self.runner.set_parameter("OffsetY", float(center[1]))
        return dict(guard or {}, OffsetX=center[0], OffsetY=center[1], status=[x.status, y.status])

    def _ag_step_geometry(self, rng, pts, speed_A_s=None):
        lim = self.safety_limits()
        if not (lim["level1_scan_range_A"][0] <= rng <= lim["level1_scan_range_A"][1]):
            return {"error": f"range {rng} A outside Level-1 limits {lim['level1_scan_range_A']}"}
        if not (lim["level1_scan_points"][0] <= pts <= lim["level1_scan_points"][1]):
            return {"error": f"points {pts} outside Level-1 limits {lim['level1_scan_points']}"}
        guard = None
        if not self.runner.dry_run:
            r0 = self._ag_cur_frame()[2]
            if r0 > 0 and abs(rng - r0) > 0.05 * r0:
                guard = self._ag_stm_guard(f"range change {r0:.0f} -> {rng:.0f} A", range_change=True)
                if guard and guard.get("stop"):
                    return guard
        rec = self.runner.setup_scan_geometry(range_A=rng, points=pts)
        out = dict(guard or {}, range_A=rng, points=pts, status=rec.status)
        if speed_A_s:
            out.update(self._ag_set("dsp-fbs-scan-speed-scan", round(float(speed_A_s), 1)))
        return out

    SCAN_SANITY = (("MainAutoSave", "TRUE", "Auto Save"),     # else the scan is not saved
                   ("SCAN-REPEAT", "FALSE", "Repeat"))        # else the scan never ends and the plan never continues

    def _ag_scan_sanity(self, keep_sls=False):
        """operator rule (2026-12-08): before an agent scan, Auto Save must be ON, Repeat OFF and SLS off -- a human
        may have (un)ticked them. Corrected and verified via the GXSM remote actions [UN|GET]CHECK-... and the SLS
        entries SPMC-sls-xs/xn/ys/yn (all 0 = SLS off)."""
        if self.runner.dry_run:
            return {"dry_run": True}
        gx, out = self.runner.connect(), {}
        for key, want, label in self.SCAN_SANITY:
            have = str(gx.action("GETCHECK-" + key)).strip().upper()
            if have != want:
                gx.action(("CHECK-" if want == "TRUE" else "UNCHECK-") + key)
                time.sleep(0.3)
                now = str(gx.action("GETCHECK-" + key)).strip().upper()
                out[label] = f"{have} -> {now}"
                if now != want:
                    out["stop"] = f"{label} could not be set to {want} (still {now}) -- check GXSM before scanning"
            else:
                out[label] = have
        # SLS (sub line scan) off: all four SLS values 0 has the same effect as unticking SLS (operator, 2026-12-08)
        sls = {k: float(gx.get("SPMC-sls-" + k) or 0) for k in ("xs", "xn", "ys", "yn")}
        if keep_sls:                 # the agent's own constant-height SLS window (AFM stages): keep it
            out["SLS"] = f"kept {sls}"
        elif any(sls.values()):
            for k in sls:
                gx.set("SPMC-sls-" + k, 0)
                time.sleep(0.1)
            now = {k: float(gx.get("SPMC-sls-" + k) or 0) for k in sls}
            out["SLS"] = f"{sls} -> {now}"
            if any(now.values()):
                out["stop"] = f"SLS window could not be cleared (still {now}) -- check GXSM before scanning"
        else:
            out["SLS"] = "off"
        return out

    LEVEL_MAX_SLOPE = 0.001      # A/A along fast X (1 A per 1000 A; ~6 pm over a 60 A AFM frame)

    LEVEL_MIN_FLAT_FRAC = 0.6    # below this the surface is not 'mostly flat' -> the operator levels by hand

    def _ag_robust_fast_x_slope(self, line_count=64):
        """fast-X slope of the recent lines, robust against steps and molecules: median of the pixel-to-pixel height
        differences along X; differences far outside the terrace distribution (steps, molecule edges) are excluded.
        Returns (slope A/A, flat fraction, plain line-fit slope for comparison, rotation)."""
        import numpy as np
        from microscope_coordinates import ScanGeometry
        gx = self.runner.connect()
        dims = gx.get_dimensions(0)
        ny, y = int(dims[1]), int(float(gx.y_current()))
        y0 = max(0, min(ny - 1, y) - int(line_count) + 1)
        yn = max(1, min(int(line_count), y - y0 + 1))
        strip = np.asarray(self.runner.get_slice_array(gx, 0, 0, 0, y0, yn), float)
        S = self.runner._scan_settings(0)
        px = ScanGeometry.from_settings(S).step_x_A
        d = (np.diff(strip, axis=1) / px).ravel()
        d = d[np.isfinite(d)]
        if d.size < 50:
            raise ValueError("not enough scan data for a slope")
        m = float(np.median(d))
        mad = float(np.median(np.abs(d - m))) * 1.4826 + 1e-9
        keep = np.abs(d - m) < 4 * mad
        sl = float(np.median(d[keep]))
        # 'mostly flat': per line, the fraction within +-0.5 A of the line's dominant terrace level (slope removed);
        # molecules (1.5-2 A) and a second terrace behind a step count as not flat. Calibrated on 2026-12-08 maps:
        # flat 86 %, one big step 69 %, step + ribbons 44-49 %, dense ribbon zoom 35 % (slope there bogus).
        xa = np.arange(strip.shape[1]) * px
        fr = []
        for line in strip:
            r = (line - sl * xa)
            r = r[np.isfinite(r)]
            if r.size < 10:
                continue
            h, e = np.histogram(r, bins=np.arange(r.min(), r.max() + 0.1, 0.1))
            fr.append(float(np.mean(np.abs(r - (e[np.argmax(h)] + 0.05)) < 0.5)))
        flat = float(np.median(fr)) if fr else 0.0
        prof = np.nanmean(strip, axis=0)
        ok = np.isfinite(prof)
        fit = float(np.polyfit(xa[ok], prof[ok], 1)[0]) if ok.sum() > 3 else None
        self._ag_level_last = {"xa": xa, "prof": prof, "slope": sl, "fit": fit, "flat": flat, "y0": y0, "yn": yn,
                               "d": d, "keep_lo": m - 4 * mad, "keep_hi": m + 4 * mad}   # for the Scan Leveling tab plot
        return sl, flat, fit, float(S.get("Rotation", 0.0)), S

    @staticmethod
    def _ag_level_axis(rot):
        """which leveling slope the fast scan axis measures, and the sign factor relative to rotation 0:
        0 -> slope-x (+1), 180 -> slope-x (-1), +90 -> slope-y (-1: fast axis along world -Y, operator 2026-12-10),
        -90/270 -> slope-y (+1). None for other rotations."""
        r = float(rot) % 360.0
        for c, key, fac in ((0, "dsp-adv-scan-slope-x", 1.0), (360, "dsp-adv-scan-slope-x", 1.0),
                            (180, "dsp-adv-scan-slope-x", -1.0), (90, "dsp-adv-scan-slope-y", -1.0),
                            (270, "dsp-adv-scan-slope-y", 1.0)):
            if abs(r - c) <= 5:
                return key, fac
        return None, 0.0

    def _ag_step_level_check(self, goal=None, wait_lines=64, max_wait_s=360, sign=None, gain=None, dmax=None,
                             verify_delay_s=None, verify_lines=None, max_slope=None):
        """operator rule (2026-12-08): after a hyperjump / initial start (piezo creep!) and before constant-height AFM,
        check that the scan is level along the fast X axis and correct it. Pre-requisite: a mostly flat surface.
        Robust slope (steps and molecules excluded); if the surface is not mostly flat the operator levels by hand
        (inspecting the scan lines). Correction like the Scan Leveling tab: dsp-adv-scan-slope-x += sign*gain*slope,
        |delta| <= max_abs_delta, verify after the delay; worse -> the previous value is restored."""
        if self.runner.dry_run:
            return {"dry_run": True}
        gx = self.runner.connect()
        t0 = time.time()
        while time.time() - t0 < max_wait_s:                 # needs >= wait_lines fresh lines of the running scan
            try:
                y = int(float(gx.y_current()))
            except Exception:
                y = -1
            if y >= wait_lines:
                break
            time.sleep(3.0)
        else:
            return {"stop": f"level check: only {y} lines after {max_wait_s} s -- is a scan running?"}
        sl, flat, fit, rot, S = self._ag_robust_fast_x_slope(wait_lines)
        max_slope = self.LEVEL_MAX_SLOPE if max_slope is None else float(max_slope)
        out = {"slope_A_per_A": round(sl, 5), "flat_fraction": round(flat, 2),
               "plain_fit_slope": None if fit is None else round(fit, 5)}
        ax_key, ax_fac = self._ag_level_axis(rot)
        if ax_key is None:
            out["stop"] = f"scan rotation {rot:.0f} deg: level by hand (fast axis is not X or Y)"
            return out
        if flat < self.LEVEL_MIN_FLAT_FRAC:
            out["stop"] = (f"surface not mostly flat here ({flat:.0%} flat terrace in the recent lines: steps / molecules) "
                           "-- please level by hand (Scan Leveling tab, inspecting the scan lines)")
            return out
        if abs(sl) <= max_slope:
            out["level"] = "ok"
        else:
            key = ax_key
            prev = float(S.get(key) or 0.0)
            cd = self.controller_default
            sign = float(cd("scan_leveling.correction_sign", -1.0) if sign is None else sign)
            gain = float(cd("scan_leveling.correction_gain", 1.0) if gain is None else gain)
            dmax = float(cd("scan_leveling.max_abs_delta", 0.005) if dmax is None else dmax)
            vdel = float(cd("scan_leveling.verify_delay_s", 20.0) if verify_delay_s is None else verify_delay_s)
            vlin = int(cd("scan_leveling.verify_line_count", 16) if verify_lines is None else verify_lines)
            # sign = the rotation-0 convention; the fast axis direction in world coordinates flips it
            delta = max(-dmax, min(dmax, ax_fac * sign * gain * sl))
            out["sign_used"] = ax_fac * sign
            setter = (lambda v: self.runner.set_scan_slope_leveling(slope_x=v)) if key.endswith("x") else \
                (lambda v: self.runner.set_scan_slope_leveling(slope_y=v))
            setter(prev + delta)
            time.sleep(vdel)
            sl2, flat2, _, _, _ = self._ag_robust_fast_x_slope(vlin)
            out.update(corrected=True, parameter=key, previous=prev, applied=round(prev + delta, 6),
                       slope_after_A_per_A=round(sl2, 5))
            if abs(sl2) >= abs(sl):
                setter(prev)
                out["stop"] = ("the correction made it worse (sign / scan direction?) -- previous value restored; "
                               "please level by hand (Scan Leveling tab)")
            elif abs(sl2) > 2 * max_slope:
                out["stop"] = f"still tilted after the correction ({sl2:.4f} A/A) -- check the Scan Leveling tab"
        if _goal_ok(goal) and not out.get("stop"):
            import spm_goals as G
            st = G.load_state(goal)
            st["leveled_t"] = time.time()
            G.save_state(goal, st)
            G.ledger_add(goal, {"kind": "level_check", **out})
        return out

    def _ag_needs_level(self, goal):
        """level check due: a new site (hyperjump / start) and no level check since"""
        if not _goal_ok(goal):
            return False
        import spm_goals as G
        import spm_navigation as N
        st = G.load_state(goal)
        return float(st.get("leveled_t") or 0) < N.site_start(st)

    def _ag_step_start(self, keep_sls=False):
        guard = None
        if not keep_sls and not self.runner.dry_run:     # a full-frame (STM) scan: never in constant height
            guard = self._ag_stm_guard("STM scan start (full frame)", force=True)
            if guard and guard.get("stop"):
                return guard
        chk = self._ag_scan_sanity(keep_sls=keep_sls)
        if guard:
            chk = dict(chk, **guard)
        if chk.get("stop"):
            return chk
        rec = self.runner.call_gxsm("startscan", name="agent_startscan")
        self._ag_started_t = time.time()       # live watch: a line-index drop after this is OUR new scan, not a repeat
        out = {"status": rec.status, "checks": chk}
        if self.runner.dry_run:
            return out
        # 2026-12-16: a start shortly after a stop can end at once (gxsm saved the old buffer as a new scan
        # 1 s later, e.g. Chevron880) and the plan then waited for hours. Verify the scan is still running.
        for attempt in (1, 2):
            time.sleep(4.0)
            if not self._ag_scan_ended_at_once():
                if attempt == 2:
                    out["restart"] = "first start ended at once; restarted OK"
                return out
            if attempt == 1:
                time.sleep(3.0)
                rec = self.runner.call_gxsm("startscan", name="agent_startscan_retry")
                out["status"] = rec.status
        out["stop"] = ("scan ended right after Start twice (EndOfScan within seconds, old buffer saved) "
                       "-- check GXSM / RPSPMC stream before continuing")
        return out

    @staticmethod
    def _ag_scan_ended_at_once(max_s=15.0):
        """True if the last '*StartScan' in the gxsm event log is followed by '*EndOfScan' within max_s seconds"""
        try:
            p = sorted(glob.glob(os.path.expanduser("~/Ev_*.log")), key=os.path.getmtime)[-1]
            with open(p, "rb") as f:
                f.seek(max(0, os.path.getsize(p) - 40000))
                tail = f.read().decode("utf-8", "replace").splitlines()
            i = max((k for k, ln in enumerate(tail) if "*StartScan" in ln), default=None)
            if i is None:
                return False
            t0 = time.mktime(time.strptime(tail[i][:24], "%a %b %d %H:%M:%S %Y"))
            for ln in tail[i + 1:]:
                if "*EndOfScan" in ln:
                    t1 = time.mktime(time.strptime(ln[:24], "%a %b %d %H:%M:%S %Y"))
                    return t1 - t0 <= max_s
            return False
        except Exception:
            return False

    def _ag_step_check_clean(self):
        if self.runner.dry_run:
            return {"dry_run": True}
        sls = self.active_sls_window() if hasattr(self, "active_sls_window") else None
        img, meta = self.runner.fetch_scan_image_to_line(channel=0, store_last=False, sls_window=sls)
        import numpy as np
        a = np.asarray(img, float)
        if a.shape[0] < 20:
            return {"stop": f"only {a.shape[0]} lines scanned yet -- execute this check again a bit later"}
        res = self._ag_quality(a)
        if not res["clean"]:
            res["stop"] = "scan not clean -- check tip / conditions before AFM"
        return res

    def _ag_step_tip_to_center(self):
        self.runner.call_gxsm("stopscan", name="agent_stop_before_move")
        busy = self.scan_is_busy_report()
        if busy.get("busy"):
            time.sleep(2.0)
            busy = self.scan_is_busy_report()
            if busy.get("busy"):
                return {"stop": "scan/GVP still busy: " + busy.get("reason", "")}
        rec = self.runner.move_to_scan_xy_fields_verified(0.0, 0.0)
        return {"moved_to_local": [0.0, 0.0], "status": getattr(rec, "status", rec if isinstance(rec, dict) else "?")}

    # ---- constant-height AFM in SLS windows (operator workflow, 2026-12-12) ----
    # The operator keeps the STM frame (context), raises the pixel count to ~0.125 A/px and scans constant height only
    # in SLS sub-windows set from a rectangle: (1) small window over the molecule core to adjust Z (a full frame per Z
    # step would take forever), (2) a test of the whole object + border at 20 A/s, (3) the final image of that window
    # at 15 A/s. The agent computes the same windows from the target position and size.
    @staticmethod
    def _ag_sls_pixels(S, center, w_A, h_A):
        """SLS window {xs, xn, ys, yn} (pixels of the current frame) for a w x h A box centred on the world point"""
        from microscope_coordinates import ScanGeometry
        geo = ScanGeometry.from_settings(S)
        loc = geo.world_to_local(center[0], center[1])
        tl = geo.local_to_pixel(loc.x_A - w_A / 2.0, loc.y_A + h_A / 2.0)
        nx, ny = int(geo.points_x), int(geo.points_y)
        xs = max(1, min(nx - 3, int(round(tl.px))))
        ys = max(1, min(ny - 3, int(round(tl.py))))
        xn = max(2, min(nx - 1 - xs, int(round(w_A / geo.step_x_A)) + 1))
        yn = max(2, min(ny - 1 - ys, int(round(h_A / geo.step_y_A)) + 1))
        return {"xs": xs, "xn": xn, "ys": ys, "yn": yn}, geo

    @staticmethod
    def _ag_afm_minutes(w_A, h_A, speed_A_s, px_A=AFM_PIXEL_A):
        """constant-height time per window: lines x line time; factor 1.43 = forward + 3x faster return + line overhead,
        calibrated on scan 733 (867 lines x 114 A at 15 A/s took ~157 min)"""
        return (h_A / px_A) * (w_A / speed_A_s) * 1.43 / 60.0

    def _ag_step_afm_pixels(self):
        """same frame, AFM pixel size: points = range / 0.125 A. GXSM keeps the STM image (resampled) as context."""
        if self.runner.dry_run:
            return {"dry_run": True}
        S = self.runner._scan_settings(0)
        rng = float(S.get("RangeX") or 0)
        if not rng:
            return {"stop": "no scan range readable"}
        pts = int(round(rng / AFM_PIXEL_A))
        r = self._ag_step_geometry(rng, pts)
        r["pixel_A"] = round(rng / pts, 4)
        return r

    def _ag_step_tip_to_target(self, center):
        """stop the scan and move the tip onto the target molecule (local scan coordinates of the world point)"""
        if self.runner.dry_run:
            return {"dry_run": True}
        from microscope_coordinates import ScanGeometry
        self.runner.call_gxsm("stopscan", name="agent_stop_before_move")
        busy = self.scan_is_busy_report()
        if busy.get("busy"):
            time.sleep(2.0)
            busy = self.scan_is_busy_report()
            if busy.get("busy"):
                return {"stop": "scan/GVP still busy: " + busy.get("reason", "")}
        loc = ScanGeometry.from_settings(self.runner._scan_settings(0)).world_to_local(center[0], center[1])
        guard = self._ag_stm_guard(f"tip move to ({center[0]:.0f}, {center[1]:.0f}) A",
                                   move_A=math.hypot(loc.x_A, loc.y_A))
        if guard and guard.get("stop"):
            return guard
        rec = self.runner.move_to_scan_xy_fields_verified(round(loc.x_A, 1), round(loc.y_A, 1))
        return {**(guard or {}), "moved_to_local": [round(loc.x_A, 1), round(loc.y_A, 1)],
                "status": getattr(rec, "status", rec if isinstance(rec, dict) else "?")}

    def _ag_step_afm_window(self, center, w_A, h_A, speed_A_s, stage):
        """stop, set the SLS window (w x h A on the target) and the speed, start constant height in that window only"""
        if self.runner.dry_run:
            return {"dry_run": True}
        self.runner.call_gxsm("stopscan", name="agent_stop_before_sls")
        time.sleep(1.0)
        win, geo = self._ag_sls_pixels(self.runner._scan_settings(0), center, w_A, h_A)
        if geo.step_x_A > 0.2:
            return {"stop": f"pixel {geo.step_x_A:.2f} A is too coarse for constant-height AFM -- run the AFM pixel step"}
        out = {"stage": stage, "sls": win, "window_A": [round(w_A, 1), round(h_A, 1)],
               "est_min": round(self._ag_afm_minutes(w_A, h_A, speed_A_s), 1)}
        for k in ("xs", "xn", "ys", "yn"):
            out.update(self._ag_set("SPMC-sls-" + k, win[k]))
            time.sleep(0.1)
        out.update(self._ag_set("dsp-fbs-scan-speed-scan", float(speed_A_s)))
        self._ag_afm_sls = dict(win, stage=stage)
        out.update(self._ag_step_start(keep_sls=True))
        return out

    def _ag_stm_z_reference(self, center, r_mol_A=3.0, band_A=20.0):
        """STM Topo-Z (CH0, A) of the current scan image at the target: z_mol = median within r_mol_A of the target,
        z_sub = 10th percentile of a +-band_A row band (substrate). None if not readable."""
        if not center or self.runner.dry_run:
            return None
        try:
            import numpy as np
            from microscope_coordinates import ScanGeometry
            gx = self.runner.connect()
            geo = ScanGeometry.from_settings(self.runner._scan_settings(0))
            loc = geo.world_to_local(center[0], center[1])
            pp = geo.local_to_pixel(loc.x_A, loc.y_A)
            ny, nx = int(geo.points_y), int(geo.points_x)
            b = int(band_A / geo.step_y_A)
            y0 = max(0, int(pp.py) - b)
            yn = max(1, min(ny, int(pp.py) + b) - y0)
            a = np.asarray(self.runner.get_slice_array(gx, 0, 0, 0, y0, yn), float)
            yy, xx = np.mgrid[y0:y0 + a.shape[0], 0:a.shape[1]]
            near = np.hypot((xx - pp.px) * geo.step_x_A, (yy - pp.py) * geo.step_y_A) <= r_mol_A
            ok = np.isfinite(a) & (a != 0)
            if (near & ok).sum() < 4 or ok.sum() < 100:
                return None
            return {"z_mol_A": round(float(np.median(a[near & ok])), 2),
                    "z_sub_A": round(float(np.percentile(a[ok], 10)), 2), "px": [int(pp.px), int(pp.py)]}
        except Exception:
            return None

    def _ag_current_samples(self, n=40, dt_s=0.02):
        """raw current monitor samples (pA, NOT scaled) -- passive shared-memory reads, no request to gxsm4"""
        import struct
        import spm_observers as O
        v = []
        for _ in range(n):
            try:
                with open(O.SHM_MONITORS, "rb") as f:
                    d = struct.unpack("<101d", f.read(808))
                v.append(d[19] * 1000.0)
            except Exception:
                pass
            time.sleep(dt_s)
        return v

    def _ag_calibrate_current_gain(self):
        """STM, feedback on: real current = setpoint -> gain = setpoint / monitor median (clamped; default if unsure)"""
        import numpy as np
        try:
            set_pA = float(self._ag_get("dsp-fbs-mx0-current-set")) * 1000.0
            v = self._ag_current_samples(60, 0.02)
            med = float(np.median(v)) if v else 0.0
            if set_pA > 0 and med > 0.5:
                g = set_pA / med
                if I_MON_GAIN_RANGE[0] <= g <= I_MON_GAIN_RANGE[1]:
                    return {"gain": round(g, 2), "set_pA": round(set_pA, 1), "mon_median_pA": round(med, 2)}
            return {"gain": I_MON_GAIN_DEFAULT, "set_pA": round(set_pA, 1), "mon_median_pA": round(med, 2),
                    "note": "calibration unsure -> default gain"}
        except Exception as e:
            return {"gain": I_MON_GAIN_DEFAULT, "note": f"calibration failed ({str(e)[:60]}) -> default gain"}

    def _ag_step_afm_mode(self):
        if self.runner.dry_run:
            return {"dry_run": True}
        cal = self._ag_calibrate_current_gain()          # still STM with feedback: before anything is changed
        zs = []
        for _ in range(11):                       # sf4.py measure_z(): average of 11 readings over ~1 s
            zs.append(self._ag_get("dsp-adv-dsp-zpos-mon"))
            time.sleep(0.1)
        z = float(sum(zs) / len(zs))
        # sf4 must run with the tip ON the molecule (still STM 100 mV / 10 pA): the averaged Z must match the STM
        # Topo-Z over the molecule, not the substrate (operator, 2026-12-12). Checked against the scan image.
        ref = self._ag_stm_z_reference((getattr(self, "_agent_plan", None) or {}).get("target"))
        chk = {}
        if ref:
            zm, zs_ = ref["z_mol_A"], ref["z_sub_A"]
            hgt = zm - zs_
            chk = dict(ref, z_now_A=round(z, 2), z_now_minus_mol_A=round(z - zm, 2))
            if hgt > 0.8 and z < zs_ + 0.35 * hgt:
                return {"stop": f"tip is not over the molecule: Z {z:.2f} A is near the substrate level ({zs_:.2f} A), "
                                f"the molecule is at {zm:.2f} A in the STM image -- move the tip onto it first",
                        "z_check": chk}
        out = self._ag_set("dsp-adv-dsp-zpos-ref", round(z, 2))
        if chk:
            out["z_check"] = chk
        global AFM_CURRENT_LEVEL_PA
        # 15 A/s is normally fine (20 fast, 8 very slow for noise; operator 2026-12-11)
        # start with the 0.1 nA current level as sf4.py; raised to 0.25 nA only when needed (follow-up button;
        # operator 2026-12-12: "I usually start with 0.1 and increase as required")
        for ref, v in (("dsp-adv-scan-fast-return", 3), ("dsp-fbs-mx0-current-level", 0.1), ("dsp-fbs-bias", 0.001),
                       ("dsp-fbs-scan-speed-scan", AFM_SPEED_DEFAULT_A_S)):
            out.update(self._ag_set(ref, v))
        AFM_CURRENT_LEVEL_PA = 100.0
        out["z_ref_A"] = round(z, 2)
        if getattr(self, "_ag_scanwatch", None) is not None:
            self._ag_scanwatch.afm_mode = True
        self._agent_plan["z_start"] = z
        self._agent_plan["i_gain"] = cal["gain"]
        out["current_gain"] = cal
        return out

    def _ag_step_z_approach(self):
        """lower the Z ref in APPROACH_STEP_PM steps until >= APPROACH_PEAK_N peak current readings (scaled) exceed
        APPROACH_PEAK_PA, or the current stops rising (current-level limiter holds Z) -> back to the step before that
        plateau. Never below the Shift-F4 start - APPROACH_MAX_PM, also when run again."""
        import numpy as np
        if self.runner.dry_run:
            return {"dry_run": True}
        pl = getattr(self, "_agent_plan", None) or {}
        gain = float(pl.get("i_gain") or I_MON_GAIN_DEFAULT)
        z0 = float(self._ag_get("dsp-adv-dsp-zpos-ref"))
        z_start = pl.get("z_start")
        floor = (float(z_start) if z_start is not None else z0) - APPROACH_MAX_PM / 100.0
        if z0 <= floor + 0.05:
            return {"stop": f"Z ref {z0:.2f} A is already at the approach floor ({floor:.2f} A = Shift-F4 start - "
                            f"{APPROACH_MAX_PM:.0f} pm): no further Z down. Check the image / current first.",
                    "z_ref_A": round(z0, 2)}
        z, trace, meds = z0, [], []
        while True:
            v = [x * gain for x in self._ag_current_samples(40, 0.02)]
            med = float(np.median(v)) if v else None
            npk = sum(1 for x in v if x > APPROACH_PEAK_PA)
            trace.append([round(z - z0, 2), round(med, 1) if med is not None else None, npk])
            meds.append(med)
            if npk >= APPROACH_PEAK_N:
                return {"reached": f"{npk} peak readings > {APPROACH_PEAK_PA:.0f} pA (gain {gain:.2f})",
                        "dz_pm": round((z - z0) * 100, 1), "z_ref_A": round(z, 2), "trace_dz_med_npeaks": trace}
            # limiter plateau: last 4 medians high and flat while Z went down -> the tip is held, Z ref runs away
            if len(meds) >= 4 and all(m is not None for m in meds[-4:]) and min(meds[-4:]) > 0.5 * APPROACH_PEAK_PA \
                    and max(meds[-4:]) - min(meds[-4:]) < 0.1 * max(meds[-4:]):
                zb = round(z + 3 * APPROACH_STEP_PM / 100.0, 3)       # back to where the plateau began
                self._ag_set("dsp-adv-dsp-zpos-ref", zb)
                return {"stop": f"current flat at ~{meds[-1]:.0f} pA over 4 steps: current-level limiter holds Z -> "
                                f"Z ref back to {zb:.2f} A (plateau start)", "dz_pm": round((zb - z0) * 100, 1),
                        "z_ref_A": zb, "trace_dz_med_npeaks": trace}
            if self._ag_live_state_frozen():
                return {"stop": "dF frozen (PLL?) during approach", "trace_dz_med_npeaks": trace}
            zn = z - APPROACH_STEP_PM / 100.0
            if zn < floor:
                return {"stop": f"approach floor {floor:.2f} A reached (Shift-F4 start - {APPROACH_MAX_PM:.0f} pm) "
                                f"without {APPROACH_PEAK_N} peaks > {APPROACH_PEAK_PA:.0f} pA",
                        "dz_pm": round((z - z0) * 100, 1), "z_ref_A": round(z, 2), "trace_dz_med_npeaks": trace}
            z = zn
            self._ag_set("dsp-adv-dsp-zpos-ref", round(z, 3))
            time.sleep(0.3)

    def _ag_live_state_frozen(self):
        try:
            import spm_observers as O
            return bool(O.live_state(n=6, dt_s=0.05).get("dF_frozen"))
        except Exception:
            return False


def build_agent_exec_controls(gr, backend, ui=None):
    with gr.Accordion("Execute (approve each step)", open=True):
        gr.Markdown("Uses the GUI control level and gates. **Level-1** steps (stop/start scan, frame, geometry, tip move) "
                    "can run on auto-confirm. **Level-2** steps (AFM mode, Z approach, slow scan) always need a click. "
                    "**Abort -> STM** retracts like Shift-F3 at any time.")
        with gr.Row():
            ex_play = gr.Button("Start / continue plan", variant="primary", scale=3)
            ex_pause = gr.Button("Pause plan", scale=1)
        gr.Markdown("_Start / continue plan = Arm + Auto-confirm + Auto fine-tune dips + Watch + Continue, then it carries on from where "
                    "it stands (also after a GUI restart). Level-2 steps (AFM) and dips deeper than 7 A still wait for "
                    "a click. Pause plan = no agent steps; Abort -> STM = retract now._")
        with gr.Row():
            ex_arm = gr.Checkbox(value=False, label="Arm agent actions")
            ex_auto = gr.Checkbox(value=False, label="Auto-confirm Level-1 steps")
            ex_step = gr.Number(value=None, label="Step size A/px (empty: 1.0 zoom / 0.75 AFM)", precision=2)
            ex_allow_xy = gr.Checkbox(value=False, label="Allow XY coarse motion (hyperjump)",
                                      info="hard switch, off after every restart: without it no XY coarse request is "
                                           "ever sent; with it (+ Arm, Auto-confirm, Level 3) the hyperjump runs unattended")
            ex_hj_steps = gr.Slider(1, 10, value=2, step=1, label="Hyperjump: coarse steps (direction -2 = -Y, fixed)")
            ex_dip_auto = gr.Checkbox(value=False, label="Auto-approve fine-tune dips (<= 7 A, 0 V)",
                                      info="agent-chosen site, marked in the watch picture; needs Arm + auto-confirm")
        with gr.Row():
            ex_zoom = gr.Button("Plan: zoom & scan target")
            ex_afm = gr.Button("Plan: AFM prep on target")
            ex_next = gr.Button("Execute next step", variant="primary")
            ex_hj = gr.Button("Plan: hyperjump")
            ex_abort = gr.Button("Abort -> STM", variant="stop")
        with gr.Row():
            ex_slow = gr.Button("Noisy: slow pass (8 A/s)")
            ex_closer = gr.Button("Only dark: Z 15 pm closer")
            ex_level = gr.Button("Poor contrast, Z responds at 100 pA: current level 0.25 nA")
            ex_autoz = gr.Checkbox(value=False, label="Auto Z by image (far/close/good)",
                                   info="judges the dF lines since each Z change (~70 lines), far -> 30 pm down, close "
                                        "-> half back up, good -> done; max 1.9 A down. Level 2 + Arm")
            ex_hold = gr.Checkbox(value=False, label="AFM hold: compensate Z drift / creep (1 pm steps)",
                                  info="keeps the background dF at its reference during long AFM scans; limiter starts "
                                       "lifting -> 1 pm up; max +-50 pm. Not together with Auto Z. Level 2 + Arm")
        ex_msg = gr.Markdown()
        ex_plan = gr.Markdown()
    ex_zoom.click(lambda s: backend.agent_plan("zoom", s), ex_step, [ex_msg, ex_plan])
    ex_afm.click(lambda s: backend.agent_plan("afm", s), ex_step, [ex_msg, ex_plan])
    ex_next.click(backend.agent_exec_next, [ex_arm, ex_auto], [ex_msg, ex_plan])
    ex_dip_auto.input(backend.agent_set_dip_auto, ex_dip_auto, ex_msg)
    ex_hj_steps.change(lambda v: backend.agent_set_flag("_ag_hj_steps", str(int(v))), ex_hj_steps, None)
    ex_allow_xy.input(lambda v: (backend.agent_set_flag("_ag_allow_xy", v),
                                 "**XY coarse motion ALLOWED** (hyperjump may run, Level 3 + Arm needed)." if v else
                                 "XY coarse motion not allowed.")[1], ex_allow_xy, ex_msg)
    ex_hj.click(lambda g: backend.agent_plan_hyperjump(g), ui["sgoal"] if ui else None, [ex_msg, ex_plan]) if ui else \
        ex_hj.click(lambda: backend.agent_plan_hyperjump(None), None, [ex_msg, ex_plan])
    ex_arm.change(lambda v: backend.agent_set_flag("_ag_armed", v), ex_arm, None)
    ex_auto.change(lambda v: backend.agent_set_flag("_ag_auto", v), ex_auto, None)
    ex_abort.click(backend.agent_abort_to_stm, ex_arm, [ex_msg, ex_plan])
    ex_slow.click(lambda a: backend.agent_followup("slow", a), ex_arm, [ex_msg, ex_plan])
    ex_closer.click(lambda a: backend.agent_followup("closer", a), ex_arm, [ex_msg, ex_plan])
    ex_autoz.input(backend.agent_autoz, [ex_autoz, ex_arm], [ex_msg, ex_plan])
    ex_hold.input(backend.agent_afm_hold, [ex_hold, ex_arm], [ex_msg, ex_plan])
    ex_level.click(lambda a: backend.agent_followup("level", a), ex_arm, [ex_msg, ex_plan])
    if ui is None:
        return
    with gr.Accordion("Scan watch and plan continuation", open=True):
        gr.Markdown("While a scan runs the agent shows it live (every few s, as lines come in), marks what it sees "
                    "(red: hazard > 3.5 A, cyan: chain, yellow: island/cluster, white: dot, orange: dip mound) and "
                    "reports tip changes, current spikes, Z jumps and noise. When the scan ends it **continues**: the "
                    "next step of the active plan, or a new proposal toward the goal -- executed only with your click, "
                    "or by auto-confirm for Level-1 steps that need no operator approval.")
        with gr.Row():
            lw_on = gr.Checkbox(value=False, label="Watch scan")
            lw_cont = gr.Checkbox(value=True, label="Continue toward goal when the scan ends")
            lw_protect = gr.Dropdown(choices=PROTECT_CHOICES, value=PROTECT_CHOICES[0],
                                     label="On severe event (needs Arm + level >= 1)")
            lw_adv = gr.Checkbox(value=True, label="LLM advisor (background, shadow only)",
                                 info="second opinion on major next-step / CO decisions; never executes; "
                                      "max 1 call / 10 min, GPU only if VRAM + RAM allow")
        with gr.Row():
            cu_mode = gr.Dropdown(choices=["off", "look", "look+afm"], value="off",
                                  label="Curiosity: short detours to interesting non-target structures",
                                  info="look = zoom at 0.7 A/px, look+afm = then AFM (Level 2: waits for your click); "
                                       "what is interesting is set by the goal (plan.md 'curiosity:'); never blobs / "
                                       "tall clusters; afterwards back to the plan step")
            cu_n = gr.Number(value=3, precision=0, label="Curiosity: max detours / 24 h")
            cu_min = gr.Number(value=45, precision=0, label="Curiosity: max minutes per detour")
            cu_msg = gr.Markdown()
        with gr.Row():
            lw_fig = gr.Plot(label="Live scan (local ScanX/ScanY, frame centre 0)")
            lw_md = gr.Markdown("_Scan watch off._")
        lw_map = gr.Image(label="Coverage map of this site: all frames (rotated as scanned), newest in red, features "
                                "-- refreshed ~45 s after every finished scan (Watch on, goal selected)",
                          type="filepath", interactive=False, height=520)
        gr.Timer(value=10.0, active=True).tick(backend.agent_map_image, None, lw_map, show_progress="hidden")
    ex_play.click(backend.agent_play, [ui["sgoal"], ui["folder"]],
                  [ex_arm, ex_auto, ex_dip_auto, lw_on, lw_cont, ex_msg, ex_plan])
    ex_pause.click(backend.agent_pause, None, [ex_arm, ex_auto, ex_dip_auto, ex_msg])
    if ui.get("tk_pause") is not None:
        ui["tk_pause"].click(backend.agent_pause, None, [ex_arm, ex_auto, ex_dip_auto, ex_msg])
        ui["tk_play"].click(backend.agent_play, [ui["sgoal"], ui["folder"]],
                            [ex_arm, ex_auto, ex_dip_auto, lw_on, lw_cont, ex_msg, ex_plan])
    if ui.get("cp_btn") is not None:
        ui["cp_btn"].click(backend.checkpoint_answer, [ui["sgoal"], ui["folder"], ui["cp_verdict"], ui["cp_comment"]],
                           [ex_arm, ex_auto, ex_dip_auto, lw_on, lw_cont, ex_msg, ex_plan])
    lw_adv.input(backend.advisor_enable, lw_adv, ex_msg)
    for w in (cu_mode, cu_n, cu_min):
        w.input(backend.goal_set_curiosity, [ui["sgoal"], cu_mode, cu_n, cu_min], cu_msg)
    ui["sgoal"].change(backend.goal_curiosity_ui, ui["sgoal"], [cu_mode, cu_n, cu_min, cu_msg])
    lw_timer = gr.Timer(value=2.0, active=True)
    lw_timer.tick(backend.agent_live_tick,
                  [lw_on, lw_cont, ex_auto, ex_arm, lw_protect, ui["folder"], ui["scen"], ui["backend"], ui["live"],
                   ui["goal"], ui["sgoal"]],
                  [lw_fig, lw_md, ui["out"], ui["json"], ui["map"], ex_plan, ex_msg], show_progress="hidden")


# --------------------------------------------------------------------------------------------- live scan watch (P2)
LIVE_FETCH_MIN_S = 4.0          # at most one live image fetch per 4 s, and only when new lines came in
LIVE_FETCH_MIN_S_AFM = 10.0     # constant-height AFM: 3 channels per fetch, slow lines -> fewer fetches
# default channel assignment of the scan windows (operator setup): CH0 Z/Topo, CH1 Current (nA), CH2 dFrequency (Hz)
AFM_CH_CURRENT, AFM_CH_DF = 1, 2
AFM_CURRENT_LEVEL_PA = 100.0    # sf4 / agent AFM mode current level 0.1 nA: above it Z lifts off the set height
AFM_LIFT_A = 0.1                # Z above the set height by more than this = current level reached
MAP_REFRESH_AFTER_S = 45.0      # coverage map after a scan end: past the 20 s file guard and the 30 s plan continuation
CONTINUE_AFTER_S = 30.0         # after a scan ends: > the 20 s file guard in spm_goals.update(), else the new scan is not seen
PROTECT_CHOICES = ["warn only", "stop scan", "stop scan + retract to STM"]
KIND_STYLE = {"hazard": ("#ff3030", "hazard"), "chain": ("#30e0ff", "chain"), "molecule_cluster": ("#ffdc00", "cluster"),
              "island": ("#ffdc00", "island"), "dot": ("#ffffff", "dot"), "dip_mound": ("#ff9900", "mound")}


class AgentLiveMixin:
    """The agent watches the running scan: live picture with marked features (every few s, as lines come in), hazard /
    tip-change events (spm_scan_watch), and when the scan ends it continues the plan: next step of the active plan,
    or a new proposal toward the goal -- executed only through the normal gates and confirm rules."""

    def _ag_live_state(self):
        if not hasattr(self, "_ag_live"):
            self._ag_live = {"y": -1, "t_fetch": 0.0, "settings": None, "scanning": False, "finished_t": None,
                             "fig": None, "fmap": None, "quality": None, "hazards": set(), "msg": ""}
        return self._ag_live

    def _ag_watch_obj(self, folder):
        import spm_scan_watch as W
        w = getattr(self, "_ag_scanwatch", None)
        if w is None:
            w = W.ScanWatch(folder=folder, on_event=self._ag_on_event)
            self._ag_scanwatch = w
        w.folder = folder or w.folder
        return w

    # ---- protective action on severe events (operator option; default: warn only) ----
    def _ag_on_event(self, ev):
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

    # ---- live analysis ----
    @staticmethod
    def _ag_quality(a):
        import numpy as np
        a = np.asarray(a, float)
        if a.ndim != 2 or a.shape[0] < 5:
            return None
        a = a - np.median(a, axis=1, keepdims=True)
        dl = np.abs(np.diff(np.median(a, axis=1)))
        noise = float(np.median(np.std(np.diff(a, axis=1), axis=1)))
        jumps = int((dl > 0.5).sum())
        return {"lines": int(a.shape[0]), "line_noise_A": round(noise, 3), "line_jumps": jumps,
                "clean": noise < 0.15 and jumps <= 1}

    def _ag_live_analyse(self, st):
        import numpy as np
        import spm_observers as O
        sls = self.active_sls_window() if hasattr(self, "active_sls_window") else None
        img, meta = self.runner.fetch_scan_image_to_line(channel=0, store_last=False, sls_window=sls)
        img = np.asarray(img, float)
        if img.ndim != 2 or img.shape[0] < 3:
            return
        if not st["settings"]:
            st["settings"] = self.runner._scan_settings(0)
        S = st["settings"]
        nx, ny = int(S.get("PointsX") or img.shape[1]), int(S.get("PointsY") or img.shape[0])
        h, w = img.shape[0] - 1, img.shape[1]                    # last fetched line may be partial
        y0 = int(meta.get("y_start", sls["ys"])) if sls else 0
        x0 = int(sls["xs"]) if sls else 0
        if y0 + h > ny or x0 + w > nx:                          # cached settings stale (frame changed)? re-read once
            st["settings"] = S = self.runner._scan_settings(0)
            nx, ny = int(S.get("PointsX") or img.shape[1]), int(S.get("PointsY") or img.shape[0])
        h, w = max(0, min(h, ny - y0)), max(0, min(w, nx - x0))  # never write past the frame (last line / SLS edge)
        if h < 3 or w < 3:
            return
        img = img[:h + 1, :w]
        if self._ag_is_const_height(img[:h]):
            return self._ag_live_afm(st, img[:h], meta, sls, y0, x0, h, w)
        st["afm"] = None
        full = np.zeros((ny, nx))
        full[y0:y0 + h, x0:x0 + w] = img[:h]
        scan = {"_topo": full, "nx": nx, "ny": ny, "rangex": float(S.get("RangeX")), "rangey": float(S.get("RangeY")),
                "dx": float(S.get("RangeX")) / nx, "dy": float(S.get("RangeY")) / ny,
                "offsetx": float(S.get("OffsetX") or 0), "offsety": float(S.get("OffsetY") or 0),
                "alpha": float(S.get("Rotation") or 0), "name": "live scan"}
        fmap = O.feature_map(None, None, scan=scan, window=(y0, y0 + h, x0, x0 + w)) if h >= 16 else {}
        st["fmap"], st["quality"] = fmap, self._ag_quality(img[:h])
        st["rows"], st["ny"] = y0 + h, ny
        # new tall objects appearing in the fresh lines -> event (the first ones of a scan are just learned)
        w_ = getattr(self, "_ag_scanwatch", None)
        for hz in (fmap or {}).get("hazards") or []:
            k = (round(hz["xy"][0] / 20), round(hz["xy"][1] / 20))
            if k not in st["hazards"]:
                st["hazards"].add(k)
                if w_ is not None:
                    w_._last_kind.pop("LIVE-HAZARD", None)
                    w_._emit("LIVE-HAZARD", f"tall object (> 3.5 A, h {hz.get('height_A')} A) at ({hz['xy'][0]:.0f}, "
                                            f"{hz['xy'][1]:.0f}) A world -- keep the tip away", "warn", xy=hz["xy"])
        q = st["quality"] or {}
        if w_ is not None and q and not q.get("clean") and q.get("lines", 0) >= 20:
            w_._emit("NOISY-SCAN", f"line noise {q['line_noise_A']} A, {q['line_jumps']} line jumps -- unstable tip or "
                                   f"external noise?", "warn")
        st["fig"] = self._ag_live_figure(img[:h], meta, fmap, st)

    @staticmethod
    def _ag_is_const_height(z):
        """constant height from the Z data itself: residual per line after a linear fit 0.005-0.03 A in CH-AFM,
        0.5 A in STM (same rule as spm_observers.scan_tip_state). Lines where the current level lifted Z stay a
        minority -> median."""
        import numpy as np
        if z.shape[0] < 3 or z.shape[1] < 20:
            return False
        xs, res = np.arange(z.shape[1]), []
        for row in z[::max(1, z.shape[0] // 40)]:
            pf = np.polyfit(xs, row, 1)
            res.append(float(np.std(row - np.polyval(pf, xs))))
        return float(np.median(res)) < 0.05

    def _ag_live_afm(self, st, z, meta, sls, y0, x0, h, w):
        """constant-height AFM watch: Z (CH0) is the set height unless the current level is exceeded (then Z lifts
        to protect the tip), so watch Z lifts, the Current (CH1) against the current level, and dFrequency (CH2):
        background drift (tip closer / farther), row steps (CO pickup / loss), noise and contrast."""
        import numpy as np
        w_ = getattr(self, "_ag_scanwatch", None)
        if w_ is not None:
            w_.afm_mode = True                       # stricter current rule in the monitor checks
        if time.time() - st.get("t_afm", 0) < LIVE_FETCH_MIN_S_AFM and st.get("afm"):
            return
        st["t_afm"] = time.time()
        chans = {}
        for key, ch in (("i", AFM_CH_CURRENT), ("d", AFM_CH_DF)):
            try:
                a, _ = self.runner.fetch_scan_image_to_line(channel=ch, store_last=False, sls_window=sls)
                a = np.asarray(a, float)[:h, :w]
                chans[key] = a if a.shape == z.shape else None
            except Exception as e:
                chans[key] = None
                st["afm_err"] = str(e)[:80]
        i_pA = None if chans["i"] is None else chans["i"] * 1000.0
        d = chans["d"]
        # Z lift above the set height (the set height = the lowest common Z level of the frame)
        zl = self._ag_row_lift(z)                    # set height = each line's low Z level (Z ref may step)
        lifted = zl > AFM_LIFT_A
        A = {"rows": [y0, y0 + h], "lift_max_A": round(float(zl.max()), 3),
             "lift_pct": round(100.0 * float(lifted.mean()), 2), "z_set_A": round(float(np.percentile(z, 5)), 2)}
        z0 = (getattr(self, "_agent_plan", None) or {}).get("z_start")
        if z0 is not None:
            # actual constant height vs the sf4 start (STM Z over the molecule): typically > 1 A below it once the
            # current reaches 50-100 pA; less -> hardly any contrast / inverted contrast (operator, 2026-12-12)
            A["z_below_start_A"] = round(float(z0) - A["z_set_A"], 2)
        if i_pA is not None:
            A.update(i_median_pA=round(float(np.median(i_pA)), 1), i_p99_pA=round(float(np.percentile(i_pA, 99)), 1),
                     i_max_pA=round(float(i_pA.max()), 1))
        if d is not None:
            dl = d - np.median(d, axis=1, keepdims=True)
            bg = np.array([np.median(r[np.abs(dl[k]) < 0.3]) if (np.abs(dl[k]) < 0.3).sum() > 20 else np.median(r)
                           for k, r in enumerate(d)])         # background dF per row (features excluded)
            A.update(dF_bg_first_Hz=round(float(np.median(bg[:5])), 3), dF_bg_last_Hz=round(float(np.median(bg[-5:])), 3),
                     dF_noise_Hz=round(float(np.median(np.std(np.diff(dl, axis=1), axis=1)) / np.sqrt(2)), 4),
                     dF_contrast_Hz=[round(float(np.percentile(dl, 1)), 2), round(float(np.percentile(dl, 99)), 2)])
            k = 3                                            # row step: 3-row medians before / after
            steps = [(j, float(np.median(bg[j:j + k]) - np.median(bg[j - k:j]))) for j in range(k, len(bg) - k + 1)]
            big = max(steps, key=lambda t: abs(t[1]), default=(None, 0.0))
            A["dF_row_step_Hz"], A["dF_row_step_row"] = round(big[1], 2), (None if big[0] is None else y0 + big[0])
        st["afm"] = A
        st["quality"] = None
        if d is not None:
            self._ag_afm_quality_maybe(st, d, y0 + h, y0, z)
            if (getattr(self, "_ag_hold", None) or {}).get("on"):
                self._ag_afm_hold_tick(bg, z, y0, h, i_pA)
        # events (the watch repeats a kind at most once per minute)
        if w_ is not None:
            if A["lift_pct"] > 0:
                w_._emit("I-LIMIT", f"constant height: current level reached -- Z lifted up to {A['lift_max_A']} A over "
                                    f"{A['lift_pct']}% of the pixels (rows {y0}-{y0 + h})"
                                    + (f", current max {A.get('i_max_pA')} pA" if i_pA is not None else "")
                                    + ". Tip at the limit there: retract the Z height by 0.1-0.2 A if it spreads.",
                         "severe" if A["lift_max_A"] > 2.0 else "warn", lift_A=A["lift_max_A"])
            elif i_pA is not None and A["i_max_pA"] > 0.7 * AFM_CURRENT_LEVEL_PA:
                w_._emit("I-NEAR-LIMIT", f"constant height: current up to {A['i_max_pA']} pA (p99 {A['i_p99_pA']} pA) of "
                                         f"the {AFM_CURRENT_LEVEL_PA:.0f} pA level -- close to the safety lift", "warn")
            if d is not None:
                drift = A["dF_bg_last_Hz"] - A["dF_bg_first_Hz"]
                if abs(drift) > 0.15:
                    w_._emit("dF-DRIFT", f"AFM background dF {A['dF_bg_first_Hz']} -> {A['dF_bg_last_Hz']} Hz over rows "
                                         f"{y0}-{y0 + h}: tip drifting {'closer (Z creep)' if drift < 0 else 'away'}"
                                         + (" -- current will rise over molecules" if drift < 0 else ""), "warn",
                             dF_drift_Hz=round(drift, 3))
                if A.get("z_below_start_A") is not None and A["z_below_start_A"] < 0.7 and \
                        A.get("dF_contrast_Hz") and (A["dF_contrast_Hz"][1] - A["dF_contrast_Hz"][0]) < 1.0:
                    w_._emit("Z-HIGH", f"constant height only {A['z_below_start_A']:.2f} A below the sf4 start and weak "
                                       "dF contrast: usually > 1 A down before the current reaches 50-100 pA and the "
                                       "bonds show -- 'Z closer'", "info")
                if abs(A["dF_row_step_Hz"]) > 0.4:
                    w_._emit("dF-ROW-STEP", f"AFM background dF step {A['dF_row_step_Hz']:+.2f} Hz at row "
                                            f"{A['dF_row_step_row']}: tip change (CO lost / picked up?)", "warn")
        st["fig"] = self._ag_live_afm_figure(z, i_pA, d, meta, st)

    def _ag_afm_quality_maybe(self, st, d, rows, y0=0, z=None):
        """far / close / good judgement of the live dF image (afm_quality, the pico-pilot labels) every
        AFM_Q_EVERY_ROWS new rows, in a background thread (CPU, a few s). Shown + logged; with 'Auto Z by image' on it
        judges only the rows since the last Z change (as soon as there are enough for one patch) and steps Z."""
        import threading
        import numpy as np
        q = st.setdefault("afm_q", {})
        az = getattr(self, "_ag_autoz", None) or {}
        if q.get("busy"):
            return
        try:
            from microscope_coordinates import ScanGeometry
            px = float(ScanGeometry.from_settings(st.get("settings") or {}).step_x_A)
        except Exception:
            return
        if not (0.03 < px < 0.3):
            return                                   # not an AFM pixel: no judgement
        need = int(math.ceil(64 * (45.0 / 330.0) / px)) + 2          # rows for one 64 px patch at the training pixel
        # Z ref changes (operator or agent) show as steps of the row baseline in Topo-Z (constant height: Z = Z ref
        # wherever the limiter does not lift) -> judge only the newest segment (operator 2026-12-14: "I live adjust the
        # limit and Z until the contrast looks OK -- the model picks that up within the image")
        zarr = None if z is None else np.asarray(z, float)
        steps = self._ag_z_steps(zarr) if zarr is not None and zarr.shape[0] == d.shape[0] else []
        changes = [y0 + i for i in steps]
        seg0 = max([y0] + changes)
        if az.get("on"):
            if rows < int(az.get("z_row", 0)):
                az["z_row"] = az["on_row"] = y0      # a new scan started (row 0 again): count from its start
                az["agent_rows"] = []
            mine = az.setdefault("agent_rows", [])
            ext = [c for c in changes if c >= int(az.get("on_row", y0)) and not any(abs(c - m) <= 5 for m in mine)]
            if ext:
                az["on"] = False
                az.setdefault("log", []).append(f"{time.strftime('%H:%M:%S')} off: Z changed by the operator at row "
                                                f"{ext[-1]}")
                self._ag_ledger({"kind": "autoz", "event": "off (operator Z change)", "row": ext[-1]})
                w_ = getattr(self, "_ag_scanwatch", None)
                if w_ is not None:
                    w_._emit("AUTO-Z", f"Z changed by the operator at row {ext[-1]}: auto Z by image OFF (operator "
                                       "has control; judgements continue per Z segment)", "info")
                az = {}
        if az.get("on"):
            r0 = max(0, max(int(az.get("z_row", y0)), seg0) - y0)
            if d.shape[0] - r0 < need:
                return
        else:
            r0 = max(0, seg0 - y0)
            if d.shape[0] - r0 < need:
                return
            if rows - q.get("rows", -10 ** 6) < AFM_Q_EVERY_ROWS and q.get("seg") == seg0:
                return
        dd = d[r0:].copy()
        zz = None if zarr is None else zarr[r0:]
        q["seg"], q["seg_rows"] = seg0, [y0 + r0, rows]
        try:
            q["seg_z_A"] = round(float(np.median(np.percentile(zz, 5, axis=1))), 3) if zz is not None else None
        except Exception:
            q["seg_z_A"] = None
        lim = 0.0
        if zz is not None and zz.size:
            # set height = low Z level (5 %), not the median: large lifted regions (whole molecules) would raise it
            lim = float((self._ag_row_lift(zz) > AFM_LIFT_A).mean())  # share of pixels where the limiter lifted Z
        q["busy"] = True

        def _run():
            import sys
            try:
                aq = os.path.join(os.path.dirname(os.path.abspath(__file__)), "afm_quality")
                if aq not in sys.path:
                    sys.path.insert(0, aq)
                import afm_quality as AQ
                if not os.path.exists(AQ.MODEL):
                    q.update(err="no model (afm_quality/model/afm_patch_cls.pt): run 'afm_quality.py train'")
                    return
                exm = None if zz is None or zz.shape != dd.shape else self._ag_row_lift(zz) > AFM_LIFT_A
                r = AQ.judge(dd, px, AQ.MODEL, exclude=exm)     # limiter-lifted pixels: not judged
                if r.get("error"):
                    q.update(err=r["error"])
                    return
                m = r["molecule"]
                hint = {"far": "Z closer (2022 rule: 0.3 A per image, halve on a reversal)",
                        "close": "Z back up (half the last step)", "good": "keep Z",
                        "limited": "mostly not constant height (current limiter lifts Z): more current level or Z up",
                        "none": "no molecule area yet"}[r["verdict"]]
                q.update(rows=rows, t=time.time(), verdict=r["verdict"], molecule=m, hint=hint, err=None)
                w_ = getattr(self, "_ag_scanwatch", None)
                if w_ is not None:
                    w_._emit("AFM-QUALITY", f"dF image rows {q['seg_rows'][0]}-{q['seg_rows'][1]}"
                                            + (f" (Z segment {q['seg_z_A']} A)" if q.get('seg_z_A') is not None else "")
                                            + f": {r['verdict'].upper()} -- far "
                                            f"{m['far']:.0%}, close {m['close']:.0%}, good {m['good']:.0%} -> {hint} "
                                            "(shadow judgement, no action)", "info", verdict=r["verdict"])
                self._ag_ledger({"kind": "afm_quality", "rows": rows, "verdict": r["verdict"], "molecule": m,
                                 "px_A": round(px, 4), "rows_judged": int(dd.shape[0]), "seg_rows": q.get("seg_rows"),
                                 "seg_z_A": q.get("seg_z_A"), "limit_frac": round(lim, 3),
                                 "limited_frac": r["fractions"].get("limited"),
                                 "level_pA": AFM_CURRENT_LEVEL_PA})
                if (getattr(self, "_ag_autoz", None) or {}).get("on"):
                    self._ag_autoz_step(r["verdict"], rows, m, lim)
            except Exception as e:
                q.update(err=str(e)[:120])
            finally:
                q["busy"] = False
        threading.Thread(target=_run, name="afm-quality", daemon=True).start()

    @staticmethod
    def _ag_z_steps(z, thr_A=0.08, k=3):
        """rows where the Topo-Z row baseline (5 % level per row) steps by > thr_A (a Z ref change); constant height
        only. Returns row indices (first row at the new height)."""
        import numpy as np
        if z is None or z.shape[0] < 2 * k + 1:
            return []
        b = np.percentile(z, 5, axis=1)
        out, i = [], k
        while i <= len(b) - k:
            if abs(float(np.median(b[i:i + k]) - np.median(b[i - k:i]))) > thr_A:
                j = max(range(max(1, i - k + 1), min(len(b), i + k)), key=lambda t: abs(float(b[t] - b[t - 1])))
                out.append(j)
                i = j + k
            else:
                i += 1
        return out

    @staticmethod
    def _ag_row_lift(z):
        """Z above each LINE's own set height (5 % level per row): limiter lifts, independent of Z ref changes
        between lines (hold / auto Z steps move the whole-image baseline)"""
        import numpy as np
        z = np.asarray(z, float)
        return z - np.percentile(z, 5, axis=1, keepdims=True)

    # ---- AFM hold: fine Z drift compensation during long constant-height scans (operator 2026-12-14) ----
    def agent_afm_hold(self, on, arm):
        if not on:
            hd = getattr(self, "_ag_hold", None) or {}
            if hd.get("on"):
                hd["on"] = False
                self._ag_ledger({"kind": "afm_hold", "event": "off (operator)", "total_pm": hd.get("total_pm")})
            return "AFM hold: off.", self._ag_plan_md()
        blocked = self.require_control_level(2, "AFM hold") or self.require_arm(arm, "AFM hold")
        if blocked:
            return json.dumps(blocked), self._ag_plan_md()
        if self.runner.dry_run:
            return "dry run: no AFM hold", self._ag_plan_md()
        if not (self._ag_afm_state() or {}).get("afm"):
            return "**AFM hold:** not in constant-height AFM mode -- refused.", self._ag_plan_md()
        if (getattr(self, "_ag_autoz", None) or {}).get("on"):
            return "**AFM hold:** Auto Z by image is on -- one Z controller at a time; switch Auto Z off first.", \
                self._ag_plan_md()
        z = float(self._ag_get("dsp-adv-dsp-zpos-ref"))
        st = getattr(self, "_ag_live", None) or {}
        self._ag_hold = {"on": True, "z0": z, "z": z, "total_pm": 0.0, "ref_Hz": None, "on_row": int(st.get("y", 0) or 0),
                         "last_row": int(st.get("y", 0) or 0), "log": []}
        self._ag_ledger({"kind": "afm_hold", "event": "on", "z_ref_A": z})
        return (f"**AFM hold ON** at Z ref {z:.3f} A: reference = background dF of the next {HOLD_REF_ROWS} lines, then "
                f"every {HOLD_EVERY_ROWS} lines {HOLD_STEP_PM:.0f} pm steps (max {HOLD_MAX_STEPS} per check, "
                f"+-{HOLD_MAX_PM:.0f} pm in total).", self._ag_plan_md())

    def _ag_afm_hold_tick(self, bg, z, y0, h, i_pA=None):
        import numpy as np
        hd = self._ag_hold
        rows = y0 + h
        if rows < hd["last_row"] - 2:                 # a new scan started: keep the reference, count from its start
            hd["last_row"] = y0
        if hd["ref_Hz"] is None:
            k0 = max(0, hd["on_row"] - y0) if rows >= hd["on_row"] else 0
            ref = bg[k0:]
            if len(ref) >= HOLD_REF_ROWS:
                hd["ref_Hz"] = round(float(np.median(ref[:HOLD_REF_ROWS])), 4)
                hd["last_row"] = rows
                self._ag_ledger({"kind": "afm_hold", "event": "reference", "ref_Hz": hd["ref_Hz"], "row": rows})
            return
        if rows - hd["last_row"] < HOLD_EVERY_ROWS:
            return
        k = max(0, hd["last_row"] - y0)
        recent_bg = bg[k:]
        hd["last_row"] = rows
        if len(recent_bg) < 3:
            return
        dF = float(np.median(recent_bg)) - hd["ref_Hz"]
        lift = float((self._ag_row_lift(np.asarray(z, float)[k:]) > AFM_LIFT_A).mean())
        # the Current channel (CH1, calibrated scan data -- not the low-reading monitor): peaks close to the level
        # warn before the limiter starts lifting and distorting (operator 2026-12-14)
        ipk = None
        if i_pA is not None and np.asarray(i_pA).shape[0] > k:
            ipk = float(np.percentile(np.asarray(i_pA, float)[k:], 99))
        n = 0
        why = ""
        if lift > AUTOZ_LIMIT_FRAC:
            n, why = +1, f"limiter lifts Z on {lift:.0%} of the last lines"
        elif ipk is not None and ipk > 0.8 * AFM_CURRENT_LEVEL_PA:
            n, why = +1, f"current peaks {ipk:.0f} pA > 80 % of the {AFM_CURRENT_LEVEL_PA:.0f} pA level"
        elif abs(dF) > HOLD_DF_THR_HZ:
            n = int(min(HOLD_MAX_STEPS, max(1, round(abs(dF) / HOLD_DF_THR_HZ))))
            n = n if dF < 0 else -n                # dF more negative = closer -> Z up (+); farther -> Z down (-)
            why = f"background dF {dF:+.3f} Hz vs the reference ({'creep, closer' if dF < 0 else 'drift, farther'})"
        if n == 0:
            return
        dz_pm = n * HOLD_STEP_PM
        if abs(hd["total_pm"] + dz_pm) > HOLD_MAX_PM:
            hd["on"] = False
            self._ag_ledger({"kind": "afm_hold", "event": "stop (limit)", "total_pm": hd["total_pm"], "why": why})
            w_ = getattr(self, "_ag_scanwatch", None)
            if w_ is not None:
                w_._emit("AFM-HOLD", f"AFM hold stopped: total correction would exceed {HOLD_MAX_PM:.0f} pm ({why}) -- "
                                     "check drift / tip", "warn")
            return
        zn = round(hd["z"] + dz_pm / 100.0, 4)
        res = self.run_microscope_operation("agent: AFM hold", lambda: self._ag_set("dsp-adv-dsp-zpos-ref", zn))
        if isinstance(res, dict) and res.get("status") not in (None, "ok"):
            return
        hd["z"], hd["total_pm"] = zn, round(hd["total_pm"] + dz_pm, 1)
        msg = f"{time.strftime('%H:%M:%S')} row {rows}: {why} -> Z ref {dz_pm:+.0f} pm = {zn:.3f} A (total {hd['total_pm']:+.0f} pm)"
        hd["log"].append(msg)
        self._ag_ledger({"kind": "afm_hold", "event": "step", "row": rows, "dz_pm": dz_pm, "z_ref_A": zn,
                         "dF_dev_Hz": round(dF, 4), "lift": round(lift, 3), "i_p99_pA": ipk, "total_pm": hd["total_pm"]})
        pl = getattr(self, "_agent_plan", None)
        if pl:
            pl["log"].append(msg)

    # ---- Auto Z by image (2022 pico-pilot rule, operator 2026-12-14) ----
    def agent_autoz(self, on, arm):
        if not on:
            az = getattr(self, "_ag_autoz", None) or {}
            if az.get("on"):
                az["on"] = False
                self._ag_ledger({"kind": "autoz", "event": "off (operator)", "log": az.get("log", [])[-6:]})
            return "Auto Z by image: off.", self._ag_plan_md()
        blocked = self.require_control_level(2, "auto Z by image") or self.require_arm(arm, "auto Z by image")
        if blocked:
            return json.dumps(blocked), self._ag_plan_md()
        if self.runner.dry_run:
            return "dry run: no auto Z", self._ag_plan_md()
        s = self._ag_afm_state() or {}
        if not s.get("afm"):
            return "**Auto Z by image:** not in constant-height AFM mode -- refused.", self._ag_plan_md()
        if (getattr(self, "_ag_hold", None) or {}).get("on"):
            return "**Auto Z by image:** AFM hold is on -- one Z controller at a time; switch AFM hold off first.", \
                self._ag_plan_md()
        z = float(self._ag_get("dsp-adv-dsp-zpos-ref"))
        global AFM_CURRENT_LEVEL_PA
        try:                                         # the real level (a GUI restart forgets earlier level steps)
            lv = float(self._ag_get("dsp-fbs-mx0-current-level"))
            if 0.0 < lv <= 1.0:
                AFM_CURRENT_LEVEL_PA = lv * 1000.0
        except Exception:
            pass
        pl = getattr(self, "_agent_plan", None) or {}
        floor = z - AUTOZ_MAX_DOWN_A
        if pl.get("z_start") is not None:
            floor = max(floor, float(pl["z_start"]) - APPROACH_MAX_PM / 100.0)
        st = getattr(self, "_ag_live", None) or {}
        self._ag_autoz = {"on": True, "z0": z, "z": z, "floor": round(floor, 3), "step": AUTOZ_STEP_A, "dir": 0,
                          "z_row": int(st.get("y", 0) or 0), "on_row": int(st.get("y", 0) or 0), "agent_rows": [],
                          "log": []}
        self._ag_ledger({"kind": "autoz", "event": "on", "z_ref_A": z, "floor_A": round(floor, 3)})
        return (f"**Auto Z by image ON** at Z ref {z:.2f} A, current level {AFM_CURRENT_LEVEL_PA / 1000:.2f} nA "
                f"(floor {floor:.2f} A): judges the dF lines since each Z "
                f"change (~{int(math.ceil(64 * (45.0 / 330.0) / 0.125)) + 2} lines at 0.125 A/px), far -> "
                f"{AUTOZ_STEP_A * 100:.0f} pm down, close -> back up half a step, good -> done. The scan must be "
                "running (Z-adjust window).", self._ag_plan_md())

    def _ag_autoz_step(self, verdict, row, mol, limit_frac=0.0):
        global AFM_CURRENT_LEVEL_PA
        az = self._ag_autoz
        w_ = getattr(self, "_ag_scanwatch", None)

        def done(why):
            az["on"] = False
            az["log"].append(f"{time.strftime('%H:%M:%S')} done: {why}")
            self._ag_ledger({"kind": "autoz", "event": "done", "why": why, "z_ref_A": az["z"], "log": az["log"][-8:]})
            if w_ is not None:
                w_._emit("AUTO-Z", f"auto Z by image done: {why} -- Z ref {az['z']:.2f} A", "info")
        if verdict == "good":
            return done(f"GOOD (good {mol['good']:.0%})")
        if verdict == "limited":
            verdict, limit_frac = "far", max(limit_frac, AUTOZ_LIMIT_FRAC)   # limiter decides: more current first
        if verdict not in ("far", "close"):
            return
        if verdict == "far" and limit_frac >= AUTOZ_LIMIT_FRAC:
            # poor contrast AND the current limit is hit: more current allowed (up to 0.3 nA), Z stays
            lvl = AFM_CURRENT_LEVEL_PA / 1000.0
            if lvl >= AUTOZ_LEVEL_MAX_NA - 1e-6:
                return done(f"far while the current limit ({lvl:.2f} nA, max {AUTOZ_LEVEL_MAX_NA} nA) is hit on "
                            f"{limit_frac:.0%} of the pixels -- operator decision (tip / Z)")
            new = round(min(AUTOZ_LEVEL_MAX_NA, lvl + AUTOZ_LEVEL_STEP_NA), 3)

            def _lv():
                b = self._ag_get("dsp-fbs-bias")
                if b is None or abs(b) > AFM_LEVEL_MAX_BIAS_V:
                    return {"stop": f"bias {b} V: raised level only at ~1 mV"}
                return self._ag_set("dsp-fbs-mx0-current-level", new)
            res = self.run_microscope_operation("agent: auto Z current level", _lv)
            if not isinstance(res, dict) or res.get("stop") or res.get("status") not in (None, "ok"):
                return done(f"current level not raised: {json.dumps(res, default=str)[:80]}")
            AFM_CURRENT_LEVEL_PA = new * 1000.0
            az.update(z_row=row + 1)
            msg = (f"{time.strftime('%H:%M:%S')} far + limit hit on {limit_frac:.0%} -> current level {lvl:.2f} -> "
                   f"{new:.2f} nA (Z stays) from row {row + 1}")
            az["log"].append(msg)
            self._ag_ledger({"kind": "autoz", "event": "level", "level_nA": new, "limit_frac": round(limit_frac, 3),
                             "row": row + 1})
            pl = getattr(self, "_agent_plan", None)
            if pl:
                pl["log"].append(msg)
            if w_ is not None:
                w_._emit("AUTO-Z", f"auto Z: poor contrast and the current limit hit ({limit_frac:.0%} of pixels) -> "
                                   f"current level {new:.2f} nA, Z stays", "info")
            return
        d = -1 if verdict == "far" else +1
        if az["dir"] and d != az["dir"]:
            az["step"] = az["step"] / 2.0
        if az["step"] < AUTOZ_MIN_STEP_A - 1e-9:
            return done(f"step below {AUTOZ_MIN_STEP_A * 100:.0f} pm after a reversal ({verdict})")
        zn = round(az["z"] + d * az["step"], 3)
        if zn < az["floor"]:
            return done(f"floor {az['floor']:.2f} A reached and still {verdict}")
        res = self.run_microscope_operation("agent: auto Z by image",
                                            lambda: self._ag_set("dsp-adv-dsp-zpos-ref", zn))
        if isinstance(res, dict) and res.get("status") not in (None, "ok"):
            return done(f"Z set failed: {json.dumps(res, default=str)[:80]}")
        az.update(z=zn, dir=d, z_row=row + 1)
        az.setdefault("agent_rows", []).append(row + 1)
        msg = f"{time.strftime('%H:%M:%S')} {verdict} -> Z ref {zn:.2f} A ({d * az['step'] * 100:+.0f} pm) from row {row + 1}"
        az["log"].append(msg)
        self._ag_ledger({"kind": "autoz", "event": "step", "verdict": verdict, "z_ref_A": zn, "row": row + 1})
        pl = getattr(self, "_agent_plan", None)
        if pl:
            pl["log"].append(msg)
        if w_ is not None:
            w_._emit("AUTO-Z", f"auto Z: {verdict} -> Z ref {zn:.2f} A ({d * az['step'] * 100:+.0f} pm); next "
                               "judgement on the lines from now on", "info")

    def _ag_live_afm_figure(self, z, i_pA, d, meta, st):
        import numpy as np
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        if st.get("fig") is not None:
            plt.close(st["fig"])
        try:
            ext = self.scan_extent_A(z, meta, 0)
        except Exception:
            ext = None
        panels = [(d - np.median(d, axis=1, keepdims=True), "dFrequency (CH2, line-flattened, Hz)", "gray")] \
            if d is not None else []
        if i_pA is not None:
            panels.append((i_pA, f"Current (CH1, pA) -- level {AFM_CURRENT_LEVEL_PA:.0f} pA", "viridis"))
        panels.append((self._ag_row_lift(z), "Z (CH0) above the line's set height (A): > 0.1 = current level hit",
                       "afmhot"))
        fig, axs = plt.subplots(len(panels), 1, figsize=(7.0, 2.3 * len(panels) + 0.6), constrained_layout=True)
        for ax, (a, t, cm) in zip(np.atleast_1d(axs), panels):
            if cm == "afmhot":                       # Z lift: 0 .. largest lift, so single lifted spots show
                lo, hi = 0.0, max(float(a.max()), 0.2)
            else:
                lo, hi = np.percentile(a, [1, 99.7])
                hi = max(hi, lo + 1e-3)
            im = ax.imshow(a, cmap=cm, vmin=lo, vmax=hi, extent=ext, origin="upper", interpolation="nearest")
            ax.set_title(t, fontsize=8)
            plt.colorbar(im, ax=ax, fraction=0.025)
        A = st.get("afm") or {}
        q = st.get("afm_q") or {}
        qs = (f"\nimage quality (rows to {q['rows']}): {q['verdict'].upper()} -- far {q['molecule']['far']:.0%} / "
              f"close {q['molecule']['close']:.0%} / good {q['molecule']['good']:.0%} -> {q['hint']}"
              if q.get("verdict") else (f"\nimage quality: {q['err']}" if q.get("err") else ""))
        fig.suptitle(f"AFM live {time.strftime('%H:%M:%S')}: rows {A.get('rows')} | Z lift max {A.get('lift_max_A')} A "
                     f"({A.get('lift_pct')}%) | I max {A.get('i_max_pA')} pA | dF bg {A.get('dF_bg_first_Hz')} -> "
                     f"{A.get('dF_bg_last_Hz')} Hz, noise {A.get('dF_noise_Hz')} Hz" + qs, fontsize=8)
        return fig

    @staticmethod
    def _ag_live_num(st, f):
        """stable object numbers for one scan (#1, #2, ...): the same object keeps its number while lines come in;
        the operator refers to them in 'Steer the agent' ('#3 zoom', '#3 afm')"""
        ids = st.setdefault("live_ids", [])
        r = max(30.0, 0.5 * float(f.get("length_A") or 0))
        hit = min(((math.hypot(o["xy"][0] - f["xy"][0], o["xy"][1] - f["xy"][1]), o) for o in ids),
                  key=lambda t: t[0], default=(1e9, None))
        if hit[1] is not None and hit[0] <= r:
            hit[1].update(xy=list(f["xy"]), length_A=f.get("length_A"), kind=f["kind"])
            return hit[1]["n"]
        ids.append({"n": len(ids) + 1, "xy": list(f["xy"]), "length_A": f.get("length_A"), "kind": f["kind"]})
        return len(ids)

    def _ag_live_cand(self, st, n, f):
        """the goal candidate (P-id) or operator target at a numbered live object, so '#2' in the picture and 'P93'
        in the plan / advisor text can be matched (operator, 2026-12-12); cached per state.json mtime"""
        goal = getattr(self, "_ag_sgoal", None) or getattr(self, "_ag_cur_goal", None)
        if not _goal_ok(goal):
            return None
        try:
            import spm_goals as G
            p = G.goal_path(goal, "state.json")
            mt = os.path.getmtime(p)
            cache = getattr(self, "_ag_cand_cache", None)
            if not cache or cache[0] != (goal, mt):
                gs = G.load_state(goal)
                pts = [(cid, c["xy"]) for cid, c in (gs.get("candidates") or {}).items()]
                pts += [(t["id"], t["xy"]) for t in gs.get("operator_targets") or [] if t.get("xy")]
                cache = self._ag_cand_cache = ((goal, mt), pts)
            r = max(40.0, 0.5 * float(f.get("length_A") or 0))
            d, cid = min(((math.hypot(xy[0] - f["xy"][0], xy[1] - f["xy"][1]), cid) for cid, xy in cache[1]),
                         default=(1e9, None))
            cid = cid if d <= r else None
        except Exception:
            cid = None
        for o in st.get("live_ids") or []:
            if o["n"] == n:
                o["cid"] = cid
        return cid

    def _ag_live_figure(self, img, meta, fmap, st):
        import numpy as np
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        if st.get("fig") is not None:
            plt.close(st["fig"])
        a = img - np.median(img, axis=1, keepdims=True)
        lo, hi = np.percentile(a, [1, 99.5])
        try:
            ext = self.scan_extent_A(img, meta, 0)
        except Exception:
            ext = None
        fig, ax = plt.subplots(figsize=(6.4, 6.0), constrained_layout=True)
        ax.imshow(a, cmap="afmhot", vmin=lo, vmax=hi, extent=ext, origin="upper", interpolation="nearest")
        n = 0
        fr = (fmap or {}).get("frame") or {}
        (rx, ry), (pnx, pny) = fr.get("range_A") or (None, None), fr.get("px") or (None, None)
        for f in (fmap or {}).get("features") or []:
            col, lab = KIND_STYLE.get(f["kind"], ("#bbbbbb", f["kind"]))
            lx, ly = f["local_xy"]
            lw = 2.0 if f["kind"] == "hazard" else 1.4
            if rx and pnx and f.get("bbox_px"):          # tight box from the pixel bbox (full frame -> local A)
                r0, r1, c0, c1 = f["bbox_px"]
                dx, dy = float(rx) / pnx, float(ry) / pny
                x0, x1 = c0 * dx - rx / 2, (c1 + 1) * dx - rx / 2
                y1, y0 = ry / 2 - r0 * dy, ry / 2 - (r1 + 1) * dy
                ax.add_patch(plt.Rectangle((x0, y0), x1 - x0, y1 - y0, fill=False, ec=col, lw=lw))
                tx, ty = x1, y1
            else:
                r = max(f.get("width_A") or 10.0, 10.0) / 2
                ax.add_patch(plt.Circle((lx, ly), r, fill=False, color=col, lw=lw))
                tx, ty = lx + r, ly
            if f["kind"] in ("chain", "molecule_cluster", "island"):
                n = self._ag_live_num(st, f)
                cid = self._ag_live_cand(st, n, f)
                ax.text(tx, ty, f"#{n}" + (f" {cid}" if cid else ""), color=col, fontsize=9, weight="bold")
            elif f["kind"] == "hazard":
                ax.text(tx, ty, "!", color=col, fontsize=11, weight="bold")
        pl = getattr(self, "_agent_plan", None)
        if pl and pl.get("kind") == "tip_tune" and pl["next"] < len(pl["steps"]) and st.get("settings"):
            try:
                from microscope_coordinates import ScanGeometry
                l_ = ScanGeometry.from_settings(st["settings"]).world_to_local(*pl["target"])
                ax.plot(l_.x_A, l_.y_A, "*", color="#ffdc00", ms=16, mec="k")
                ax.add_patch(plt.Circle((l_.x_A, l_.y_A), 50, fill=False, ec="#ffdc00", lw=1.2, ls="--"))
                ax.text(l_.x_A + 12, l_.y_A + 12, "DIP", color="#ffdc00", fontsize=10, weight="bold")
            except Exception:
                pass
        tgt = (getattr(self, "_ag_last_action", None) or {})
        if pl and pl.get("kind") in ("zoom", "afm", "survey") and tgt.get("candidate") and st.get("settings"):
            try:                                     # the plan's target candidate, so 'P93' in the text has a place
                from microscope_coordinates import ScanGeometry
                l_ = ScanGeometry.from_settings(st["settings"]).world_to_local(*pl["target"])
                ax.plot(l_.x_A, l_.y_A, "+", color="#30ff60", ms=18, mew=2)
                ax.text(l_.x_A + 6, l_.y_A - 14, f"{tgt['candidate']} (plan target)", color="#30ff60", fontsize=9,
                        weight="bold")
            except Exception:
                pass
        q = st.get("quality") or {}
        cnt = (fmap or {}).get("counts") or {}
        ax.set_title(f"live {time.strftime('%H:%M:%S')}: rows {st.get('rows')}/{st.get('ny')} | "
                     + ", ".join(f"{k} {v}" for k, v in cnt.items())
                     + (f"\nnoise {q.get('line_noise_A')} A, jumps {q.get('line_jumps')}"
                        f" -> {'clean' if q.get('clean') else 'NOT clean'}" if q else ""), fontsize=9)
        ax.set_xlabel("local ScanX (A)")
        ax.set_ylabel("local ScanY (A)")
        return fig

    @staticmethod
    def _ag_scan_interrupted():
        """True if the last scan end in the gxsm event log is 'EndOfScan : interrupted' (stopped by hand)"""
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
        setattr(self, name, bool(value) if not isinstance(value, str) else value)

    def _ag_goal_step_cached(self, goal):
        """the goal plan's current step, recomputed at most every 30 s (it reads the goal files)"""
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
        """one place that says what is going on and whether YOUR input is needed. No microscope calls: it reads
        the GUI's own state (executor plan, operation lock, scan watch, checkboxes, goal state)."""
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
                L.append("Watch events: " + " | ".join(f"{e['time']} {'**SEVERE** ' if e['severity'] == 'severe' else ''}"
                                                       f"{e['kind']}" for e in reversed(ev)))
        if st.get("msg"):
            L.append(f"_{st['msg']}_")
        return "\n\n".join(L)

    # ---- continue the plan when a scan ends ----
    def _advisor(self):
        """the background shadow advisor (LLM second opinion, no authority; spm_advisor.py)"""
        adv = getattr(self, "_shadow_adv", None)
        if adv is None:
            import spm_advisor
            adv = self._shadow_adv = spm_advisor.ShadowAdvisor(vram_used_mb, MODEL_VRAM_MB, VRAM_LIMIT_MB)
        return adv

    def advisor_enable(self, on):
        self._advisor().enabled = bool(on)
        return ("**LLM advisor on** (background, shadow only: it never executes; at most one call per 10 min, GPU only "
                "when VRAM and RAM allow)." if on else "LLM advisor off.")

    ADV_SPONT_CO_S = 1800.0      # CO check on ordinary STM scans (spontaneous pickup): at most every 30 min

    def _advisor_submit(self, sgoal, folder, prev_plan, m):
        """after a goal step was decided: a CO check after CO-related scans, else a next-step opinion -- only when
        the decision is a major one (the plan kind changed, or the agent waits / asks)"""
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

    def _ag_map_refresh_async(self, goal, folder):
        """background: ingest the new scans into the goal state (frames, features) and redraw the coverage map
        -> agent/goals/<goal>/nav_map.png (files only, no PySHM, no microscope access)"""
        import threading
        if getattr(self, "_ag_map_thread", None) is not None and self._ag_map_thread.is_alive():
            return

        def run():
            import matplotlib.pyplot as plt
            import spm_goals as G
            try:
                G.update(goal, folder)
                fig = self.goal_nav_figure(goal)
                if fig is not None:
                    out = G.goal_path(goal, "nav_map.png")
                    fig.savefig(out + ".tmp.png", dpi=90)
                    os.replace(out + ".tmp.png", out)
                    plt.close(fig)
                    self._ag_map_png = out
            except Exception as e:
                self._ag_map_err = str(e)[:160]
        self._ag_map_thread = threading.Thread(target=run, name="coverage-map", daemon=True)
        self._ag_map_thread.start()

    def agent_map_image(self):
        """GUI timer: the coverage map file when it changed since the last call"""
        import gradio as gr
        p = getattr(self, "_ag_map_png", None)
        if not p or not os.path.exists(p):
            return gr.skip()
        m = os.path.getmtime(p)
        if m == getattr(self, "_ag_map_shown", None):
            return gr.skip()
        self._ag_map_shown = m
        return p

    def agent_live_tick(self, watch_on, cont, auto, arm, protect, folder, scen, be, live, goal, sgoal=None):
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
                    if self._ag_scan_interrupted():
                        # the operator stopped the scan on purpose (manual work, coarse move, ...): do NOT continue
                        st["finished_t"], st["user_stopped"] = None, time.time()
                        res["msg"] = ("**You stopped the scan -> the plan is paused** (no automatic next step). "
                                      "Press *Start / continue plan* when you want it to carry on.")
            except Exception as e:
                st["msg"] = f"live view: {str(e)[:120]}"
            if st.get("user_stopped"):
                st["finished_t"] = None                  # paused by the operator: no automatic continuation at all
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


# --------------------------------------------------------------------------------------------- goals and plans
METHODS = ["STM zoom", "HR-AFM (CO tip)", "STS / dI/dV", "manipulation", "other"]


def _goal_ok(goal):
    return bool(goal) and goal != "(none)"


class GoalGuiMixin:
    """Universal goals: agent/goals/<goal>/goal.md (operator's text), discussions/*.md (chat with the local agent or
    a large model), plan.md (drafted by the agents, edited and saved by the operator; the code runs its steps),
    refs/ (attached images, structures, documents), notebook/ledger/state (evidence)."""

    # ---- goal ----
    def goal_choices(self):
        import spm_goals as G
        return ["(none)"] + G.list_goals()

    def goal_create(self, name):
        import gradio as gr
        import spm_goals as G
        if not (name or "").strip():
            return gr.update(), "Enter a short name for the new goal.", ""
        n = G.create_goal(name)
        return gr.update(choices=self.goal_choices(), value=n), f"Goal **{n}** created. Describe it below and save.", \
            open(G.goal_path(n, "goal.md")).read()

    def goal_load(self, goal):
        """everything the goal panel shows when a goal is selected"""
        import gradio as gr
        import spm_goals as G
        if not _goal_ok(goal):
            return "", "", gr.update(choices=[], value=None), [], gr.update(choices=[])
        txt = open(G.goal_path(goal, "goal.md")).read()
        plan = open(G.goal_path(goal, "plan.md")).read() if os.path.exists(G.goal_path(goal, "plan.md")) else ""
        cur = G.current_discussion(goal)
        verd = ((G.load_playbook(goal)[0] or {}).get("verdicts") if plan else None) or ["confirmed", "not seen", "unclear"]
        return txt, plan, gr.update(choices=G.list_discussions(goal), value=cur), G.discussion_messages(goal, cur), \
            gr.update(choices=verd, value=verd[-1])

    def goal_save(self, goal, txt):
        import spm_goals as G
        if not _goal_ok(goal):
            return "Choose or create a goal first."
        p = G.goal_path(goal, "goal.md")
        if os.path.exists(p):
            shutil.copy2(p, G.goal_path(goal, "history", "goal." + dt.datetime.now().strftime("%Y%m%d-%H%M%S") + ".md"))
        open(p, "w").write(txt)
        return "goal.md saved (previous version in history/)."

    # ---- discussion ----
    def goal_disc_select(self, goal, disc):
        import spm_goals as G
        if not _goal_ok(goal) or not disc:
            return []
        st = G.load_state(goal)
        st["discussion"] = disc
        G.save_state(goal, st)
        return G.discussion_messages(goal, disc)

    def goal_disc_new(self, goal, title):
        import gradio as gr
        import spm_goals as G
        if not _goal_ok(goal):
            return gr.update(), [], ""
        fn = G.new_discussion(goal, title or "discussion")
        return gr.update(choices=G.list_discussions(goal), value=fn), [], ""

    def goal_chat_turn(self, goal, disc, msg, who, backend):
        import spm_goals as G
        if not _goal_ok(goal):
            return [], msg
        if who == "note":
            if (msg or "").strip():
                G.discussion_add(goal, "operator", msg, disc)
            return G.discussion_messages(goal, disc), ""
        gpu = True
        if who == "local":
            gpu = "CPU" not in backend
            if gpu:
                v = vram_used_mb()
                gpu = v is not None and v + MODEL_VRAM_MB <= VRAM_LIMIT_MB
        G.chat(goal, msg, who=who, gpu=gpu, disc=disc)
        return G.discussion_messages(goal, disc), ""

    def goal_attach(self, goal, disc, files, pasted, note):
        import spm_goals as G
        if not _goal_ok(goal):
            return "Choose a goal first.", [], None, None, note
        paths = [f if isinstance(f, str) else getattr(f, "name", None) for f in (files or [])]
        if pasted:
            paths.append(pasted if isinstance(pasted, str) else getattr(pasted, "name", None))
        paths = [p for p in paths if p and os.path.exists(p)]
        if not paths:
            return "Nothing to attach (upload files or paste an image).", G.discussion_messages(goal, disc), None, None, note
        st = G.load_state(goal)
        st["discussion"] = disc or st.get("discussion")
        G.save_state(goal, st)
        out = [G.add_ref(goal, p, note) for p in paths]
        return ("Attached: " + "; ".join(f"`{r['file']}` ({r['summary'][:100]})" for r in out),
                G.discussion_messages(goal, disc), None, None, "")

    # ---- plan ----
    def goal_plan_draft(self, goal, who, backend):
        import spm_goals as G
        if not _goal_ok(goal):
            return "", "Choose a goal first."
        gpu = "CPU" not in backend
        txt, msg = G.draft_plan(goal, who=who, gpu=gpu)
        if txt is None:
            return (open(G.goal_path(goal, "plan.md")).read() if os.path.exists(G.goal_path(goal, "plan.md")) else ""), msg
        return txt, f"Draft from the {who} model: {msg}. **Not saved** -- edit it, then 'Save plan'."

    def goal_plan_save(self, goal, txt):
        import spm_goals as G
        if not _goal_ok(goal):
            return "Choose a goal first."
        ok, msg = G.save_plan(goal, txt)
        return (f"plan.md saved: {msg}. The step position restarts at the top (steps already met pass again)."
                if ok else f"**Not saved:** {msg}")

    def goal_plan_reload(self, goal):
        import spm_goals as G
        p = G.goal_path(goal, "plan.md") if _goal_ok(goal) else None
        return open(p).read() if p and os.path.exists(p) else ""

    def goal_briefing(self, goal, folder):
        import spm_goals as G
        if not _goal_ok(goal):
            return "Choose a goal first."
        folder = (folder or "").strip() or latest_session_folder()
        p = G.briefing(goal, folder)
        lm, _ = G.large_model_config()
        return (f"Briefing written: `{p}`. Hand it to the large model, e.g. in Claude Code: *\"read "
                f"agent/goals/{goal}/briefing.md, answer in the discussion and revise the plan\"*."
                + ("" if lm else " (No online large model is configured; 'Ask the large model' needs `large_model` in "
                                 "the config and the API key in the environment.)"))

    # ---- run ----
    def goal_think(self, goal, folder, backend):
        md, fig, js = self._goal_think(goal, folder, backend)
        return md, fig, js, self.goal_nav_figure(goal)

    def goal_nav_figure(self, goal):
        import spm_goals as G
        import spm_navigation as N
        if not _goal_ok(goal):
            return None
        try:
            st = G.load_state(goal)
            A = G.assess(goal)
            pbdef, _ = G.load_playbook(goal)
            sp = next((x.get("params") for x in (pbdef or {}).get("steps", []) if x.get("do") == "survey"), None)
            nf = N.next_survey_frame(st, sp, A["candidates"])
            return N.plot(st, sp, A["candidates"], nf)
        except Exception:
            return None

    def _goal_think(self, goal, folder, backend):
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
        """the plan's current action as an executor plan -- nothing runs yet. Recorded in the goal ledger: the
        new plan with its reason, or why no plan was made (refusal / question / nothing to do)."""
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
        """how many agent_plan entries in a row (newest first) in the ledger have the same frame as pl; an operator
        input or a verdict in between resets it"""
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

    def goal_targets_from_gxsm(self, goal, ch_ui=1):
        """the operator draws in GXSM: every Rectangle on the scan view -> operator target with exactly that frame;
        a marker inside a rectangle -> its AFM spot candidate (read-only get_object; pixel -> world via the scan
        geometry of that channel). ch_ui: GXSM channel as the operator counts it, 1 = first (get_object is 0-based)."""
        import spm_goals as G
        from microscope_coordinates import ScanGeometry
        if not _goal_ok(goal):
            return "Choose a goal."
        try:
            ch_n = int(round(float(ch_ui if ch_ui not in (None, "") else 1)))
        except (TypeError, ValueError):
            return f"Channel '{ch_ui}' is not a number (1 = first GXSM channel)."
        if ch_n < 1:
            return "Channel numbers start at 1 (the first GXSM channel)."
        ch = ch_n - 1
        if self.runner.dry_run:
            return "dry run: no GXSM objects"
        gx = self.runner.connect()
        objs = []
        for n in range(40):
            o = gx.get_object(ch, n)
            if not o or not isinstance(o, (tuple, list)):
                break                                      # no more objects / no scan in this channel
            objs.append(o)
            time.sleep(0.05)
        geo = ScanGeometry.from_settings(self.runner._scan_settings(ch))

        def w(px, py):
            l = geo.pixel_to_local(px, py)
            W = geo.local_to_world(l.x_A, l.y_A)
            return [round(W.x_A, 1), round(W.y_A, 1)]
        rects = [o for o in objs if str(o[0]).startswith("Rectangle") and len(o) >= 5]
        marks = [w(o[1], o[2]) for o in objs if "Marker" in str(o[0]) and len(o) >= 3]
        st = G.load_state(goal)
        known = [t["xy"] for t in st.get("operator_targets") or [] if t["status"] in ("pending", "afm_here", "afm_wait")]
        added = []
        afm_now = bool((self._ag_afm_state() or {}).get("afm"))   # in AFM: no STM zoom queued, wait for 'O# afm'

        for o in rects:
            a, b = w(o[1], o[2]), w(o[3], o[4])
            c = [round((a[0] + b[0]) / 2, 1), round((a[1] + b[1]) / 2, 1)]
            if any(abs(c[0] - k[0]) < 10 and abs(c[1] - k[1]) < 10 for k in known):
                continue                                   # already registered
            rng = max(abs(b[0] - a[0]), abs(b[1] - a[1]))
            mk = next((m for m in marks if min(a[0], b[0]) <= m[0] <= max(a[0], b[0]) and
                       min(a[1], b[1]) <= m[1] <= max(a[1], b[1])), None)
            tid = G.add_operator_target(goal, c, rng, f"GXSM rectangle (operator, channel {ch_n})",
                                        range_A=round(rng + 2, 1), marker_xy=mk,
                                        size_A=[abs(b[0] - a[0]), abs(b[1] - a[1])])
            if afm_now:
                G.set_operator_target_status(goal, tid, "afm_wait", "imported in AFM mode: no STM zoom queued")
            added.append(f"{tid} at ({c[0]:.0f}, {c[1]:.0f}) A, {rng:.0f} A" + (f", marker ({mk[0]:.0f}, {mk[1]:.0f})" if mk else ""))
        self._ag_goal_cache = None
        if not added:
            return (f"No new rectangle on GXSM channel {ch_n} ({len(objs)} objects, {len(rects)} rectangles, all "
                    "known). Drawn on another channel? Set 'Rect. channel'.")
        G.discussion_add(goal, "operator", "(drawn in GXSM) look closer: " + "; ".join(added))
        ids_ = [x.split()[0] for x in added]
        cmd = " / ".join(f"{i} afm" for i in ids_)
        if afm_now:
            return (f"**AFM mode:** targets from GXSM channel {ch_n}: " + "; ".join(added)
                    + f". NO STM zoom queued. Type **{cmd}** in Steer the agent for an AFM window of exactly that "
                    "rectangle (same Z, no move, your click).")
        return (f"Operator targets from GXSM channel {ch_n}: " + "; ".join(added)
                + f" -- zoomed next (STM), before more mapping. (In AFM mode: **{cmd}** in Steer instead.)")

    def goal_step_done(self, goal, comment):
        import spm_goals as G
        self._ag_goal_cache = None
        if not _goal_ok(goal):
            return "Choose a goal."
        res = G.playbook_state(goal, advance=False)
        if not res:
            return "No plan."
        G.mark_step_done(goal, res["step"]["id"], comment)
        G.discussion_add(goal, "operator", f"(step done) {res['step']['id']}" + (f" -- {comment}" if comment else ""))
        return f"Step {res['step']['id']} marked done. 'Update evidence + next step' moves on."

    def goal_focus(self, goal, cid):
        """'P9' = work on P9 next; 'P9 1917 -215 60' = also set its AFM spot (world A) and frame size"""
        import spm_goals as G
        parts = (cid or "").replace(",", " ").split()
        cid = (parts[0] if parts else "").strip().upper()
        if cid == "ZOOM" and len(parts) >= 3 and _goal_ok(goal):
            try:
                xy, L = [float(parts[1]), float(parts[2])], float(parts[3]) if len(parts) >= 4 else 100.0
            except ValueError:
                return "Use: zoom x y [length]  (world A, as on GXSM)"
            tid = G.add_operator_target(goal, xy, L, "operator pick")
            G.discussion_add(goal, "operator", f"(look closer) operator target {tid} at ({xy[0]:.0f}, {xy[1]:.0f}) A")
            self._ag_goal_cache = None
            return f"Operator target {tid} added: zoomed next, before more mapping."
        if len(parts) >= 3 and _goal_ok(goal):
            try:
                xy = [float(parts[1]), float(parts[2])]
                rng = float(parts[3]) if len(parts) >= 4 else 60.0
            except ValueError:
                return "Use: P9  or  P9 x y [range]  (world A)"
            hz = [h["xy"] for h in G.load_state(goal).get("hazards") or []]
            ok, msg = G.set_afm_spot(goal, cid, xy, rng, "set by the operator", avoid=hz)
            if not ok:
                return f"**Not set:** {msg}"
            G.discussion_add(goal, "operator", f"(AFM spot) {msg}")
        if not _goal_ok(goal):
            return "Choose a goal."
        st = G.load_state(goal)
        if cid not in st["candidates"]:
            return f"Unknown candidate '{cid}'."
        st.setdefault("playbook", {}).update(candidate=cid)
        st["playbook"].setdefault("zoomed", {}).pop(cid, None)
        G.save_state(goal, st)
        G.ledger_add(goal, {"kind": "operator_focus", "candidate": cid})
        G.discussion_add(goal, "operator", f"(focus) Work on candidate {cid} next.")
        return f"Focus set: {cid} at {st['candidates'][cid]['xy']}."

    def goal_verdict(self, goal, cid, verdict, method, comment):
        import spm_goals as G
        self._ag_goal_cache = None
        if not _goal_ok(goal):
            return "Choose a goal."
        cid = (cid or "").strip().upper() or None
        G.add_verdict(goal, cid, verdict, method, comment or "")
        G.discussion_add(goal, "operator", f"(verdict) {cid or '-'}: **{verdict}** by {method}" + (f" -- {comment}" if comment else ""))
        return f"Recorded: {cid or '-'} {verdict} ({method})."

    def goal_new_site(self, goal, start_scan):
        import spm_goals as G
        if not _goal_ok(goal):
            return "Choose a goal.", None
        return self.agent_new_site(goal, start_scan), self.goal_nav_figure(goal)

    def goal_co_tip(self, goal, on):
        import spm_goals as G
        if not _goal_ok(goal):
            return ""
        st = G.load_state(goal)
        st["co_tip"] = bool(on)
        st["co_pick"] = {"n": 0, "t0": time.time()}        # pickup scans counted afresh
        G.save_state(goal, st)
        G.ledger_add(goal, {"kind": "co_tip", "on": bool(on)})
        return f"CO tip {'on' if on else 'off'} recorded."

    def goal_tip_flag(self, goal, state, note):
        import spm_goals as G
        if not _goal_ok(goal):
            return ""
        msg = G.set_tip_flag(goal, state, (note or "").strip())
        G.discussion_add(goal, "operator", f"({msg})")
        return msg + (" -- the plan's tip interrupt fires at the next step." if state == "degraded" else "")


def build_goal_controls(gr, backend, ag_folder, ag_backend):
    import spm_goals as G
    goals = backend.goal_choices()
    g0 = goals[1] if len(goals) > 1 else "(none)"
    i_text, i_plan, i_disc, i_msgs, i_verd = "", "", ([], None), [], ([], None)
    if _goal_ok(g0):
        i_text = open(G.goal_path(g0, "goal.md")).read()
        pp = G.goal_path(g0, "plan.md")
        i_plan = open(pp).read() if os.path.exists(pp) else ""
        i_disc = (G.list_discussions(g0), G.current_discussion(g0))
        i_msgs = G.discussion_messages(g0, i_disc[1])
        vv = ((G.load_playbook(g0)[0] or {}).get("verdicts") if i_plan else None) or ["confirmed", "not seen", "unclear"]
        i_verd = (vv, vv[-1])
    with gr.Accordion("Job planning: goal, discussion, plan, targets and verdicts (set up once)", open=False):
        with gr.Row():
            sg_goal = gr.Dropdown(choices=goals, value=g0, label="Goal", scale=2)
            backend._ag_sgoal = g0
            sg_newname = gr.Textbox(label="New goal (short name)", scale=2)
            sg_create = gr.Button("Create goal", scale=1)
        sg_status = gr.Markdown()
        with gr.Tabs():
            with gr.Tab("Goal"):
                gr.Markdown("Free text: what you want to find out or achieve, what you know and suspect, what would "
                            "count as success, constraints. The agents read it before every answer.")
                sg_text = gr.Textbox(value=i_text, lines=16, label="goal.md", show_label=True)
                sg_tsave = gr.Button("Save goal")
            with gr.Tab("Discussion"):
                with gr.Row():
                    sg_disc = gr.Dropdown(choices=i_disc[0], value=i_disc[1], label="Discussion", scale=2)
                    sg_dtitle = gr.Textbox(label="New discussion title", scale=2)
                    sg_dnew = gr.Button("New discussion", scale=1)
                sg_chat = gr.Chatbot(value=i_msgs, label="Discussion (you / local agent / large model)", height=460)
                sg_in = gr.Textbox(label="Your message", lines=3)
                with gr.Row():
                    sg_ask = gr.Button("Ask the local agent", variant="primary")
                    sg_ask_large = gr.Button("Ask the large model (online)")
                    sg_note = gr.Button("Add to the log only")
                with gr.Row():
                    sg_files = gr.File(file_count="multiple", type="filepath", scale=2,
                                       label="Attach files: images, structures (.xyz .mol .sdf .pdb .cif), PDF, text")
                    sg_paste = gr.Image(sources=["clipboard", "upload"], type="filepath", scale=2,
                                        label="Paste an image (Ctrl-V / clipboard button)")
                    with gr.Column(scale=1):
                        sg_ref_note = gr.Textbox(label="What is it? (note)", lines=2)
                        sg_attach = gr.Button("Attach")
            with gr.Tab("Plan"):
                gr.Markdown("**plan.md**: drafted by the agents from the goal, the discussions and the attachments; edit "
                            "it here and save. The YAML block (steps, tests, interrupts) is what the code runs; "
                            "anything the code cannot measure becomes a checkpoint you confirm.")
                sg_plan = gr.Textbox(value=i_plan, lines=26, label="plan.md")
                with gr.Row():
                    sg_draft = gr.Button("Draft / revise with the local agent")
                    sg_draft_large = gr.Button("Draft / revise with the large model (online)")
                    sg_psave = gr.Button("Save plan", variant="primary")
                    sg_preload = gr.Button("Reload saved plan")
                sg_brief = gr.Button("Briefing for Claude Code / Opus (by hand)")
                with gr.Accordion("Plan format (what the code understands)", open=False):
                    gr.Markdown("```\n" + G.PLAN_FORMAT + "\n```")
            with gr.Tab("Run"):
                sg_status_panel = gr.Markdown(backend.agent_status_md(compact=True), container=True)
                gr.Timer(value=3.0, active=True).tick(lambda: backend.agent_status_md(compact=True), None,
                                                      sg_status_panel, show_progress="hidden")
                with gr.Row():
                    sg_think = gr.Button("Update evidence + next step", variant="primary")
                    sg_next = gr.Button("Plan the next step (executor)")
                    sg_done_c = gr.Textbox(label="Comment", scale=2)
                    sg_done = gr.Button("Mark current step done (operator check)")
                sg_md = gr.Markdown()
                with gr.Row():
                    sg_fig = gr.Plot(label="Candidates on the scan (world A)")
                    sg_nav = gr.Plot(label="Exploration map: explored area, frontier scores, next scouting frame")
                with gr.Accordion("Candidates / reasoning (JSON)", open=False):
                    sg_json = gr.JSON()
                with gr.Row():
                    sg_cid = gr.Textbox(label="Target id; 'P9 x y range' = AFM spot; 'zoom x y [length]' = look closer (world A)",
                                        placeholder="P1", scale=1)
                    sg_focus = gr.Button("Focus on it", scale=1)
                    sg_rect_ch = gr.Number(value=1, precision=0, minimum=1, label="Rect. channel (GXSM, 1 = first)",
                                           scale=1)
                    sg_gxsm_rect = gr.Button("Targets from GXSM rectangles", scale=1)
                    sg_verdict = gr.Dropdown(choices=i_verd[0], value=i_verd[1], allow_custom_value=True,
                                             label="Your verdict", scale=2)
                    sg_method = gr.Dropdown(METHODS, value=METHODS[0], label="Method", scale=1)
                with gr.Row():
                    sg_site_scan = gr.Textbox(label="Site starts with scan # (empty = now)", scale=2)
                    sg_site = gr.Button("New site (coarse move done)", scale=1)
                with gr.Row():
                    sg_comment = gr.Textbox(label="Comment", scale=3)
                    sg_rec = gr.Button("Record verdict", scale=1)
                    sg_co = gr.Checkbox(value=False, label="CO tip on now", scale=1)
                with gr.Row():
                    sg_tip = gr.Radio(["auto", "degraded", "ok"], value="auto", label="Tip (operator judgement)",
                                      info="degraded: tip-tune interrupt fires; ok: ignore measured flags; auto: measured",
                                      scale=2)
                    sg_tip_set = gr.Button("Set tip state", scale=1)
    loads = [sg_text, sg_plan, sg_disc, sg_chat, sg_verdict]
    sg_goal.change(backend.goal_load, sg_goal, loads)
    sg_goal.change(lambda g: backend.agent_set_flag("_ag_sgoal", g), sg_goal, None)
    sg_create.click(backend.goal_create, sg_newname, [sg_goal, sg_status, sg_text])
    sg_tsave.click(backend.goal_save, [sg_goal, sg_text], sg_status)
    sg_disc.change(backend.goal_disc_select, [sg_goal, sg_disc], sg_chat)
    sg_dnew.click(backend.goal_disc_new, [sg_goal, sg_dtitle], [sg_disc, sg_chat, sg_dtitle])
    sg_ask.click(lambda g, d, m, b: backend.goal_chat_turn(g, d, m, "local", b), [sg_goal, sg_disc, sg_in, ag_backend],
                 [sg_chat, sg_in])
    sg_ask_large.click(lambda g, d, m, b: backend.goal_chat_turn(g, d, m, "large", b),
                       [sg_goal, sg_disc, sg_in, ag_backend], [sg_chat, sg_in])
    sg_note.click(lambda g, d, m, b: backend.goal_chat_turn(g, d, m, "note", b), [sg_goal, sg_disc, sg_in, ag_backend],
                  [sg_chat, sg_in])
    sg_attach.click(backend.goal_attach, [sg_goal, sg_disc, sg_files, sg_paste, sg_ref_note],
                    [sg_status, sg_chat, sg_files, sg_paste, sg_ref_note])
    sg_draft.click(lambda g, b: backend.goal_plan_draft(g, "local", b), [sg_goal, ag_backend], [sg_plan, sg_status])
    sg_draft_large.click(lambda g, b: backend.goal_plan_draft(g, "large", b), [sg_goal, ag_backend], [sg_plan, sg_status])
    sg_psave.click(backend.goal_plan_save, [sg_goal, sg_plan], sg_status)
    sg_preload.click(backend.goal_plan_reload, sg_goal, sg_plan)
    sg_brief.click(backend.goal_briefing, [sg_goal, ag_folder], sg_status)
    sg_think.click(backend.goal_think, [sg_goal, ag_folder, ag_backend], [sg_md, sg_fig, sg_json, sg_nav])
    sg_next.click(backend.goal_plan_next, sg_goal, [sg_status, sg_md])
    sg_done.click(backend.goal_step_done, [sg_goal, sg_done_c], sg_status)
    sg_focus.click(backend.goal_focus, [sg_goal, sg_cid], sg_status)
    sg_gxsm_rect.click(backend.goal_targets_from_gxsm, [sg_goal, sg_rect_ch], sg_status)
    sg_rec.click(backend.goal_verdict, [sg_goal, sg_cid, sg_verdict, sg_method, sg_comment], sg_status)
    sg_co.change(backend.goal_co_tip, [sg_goal, sg_co], sg_status)
    sg_tip_set.click(backend.goal_tip_flag, [sg_goal, sg_tip, sg_comment], sg_status)
    sg_site.click(backend.goal_new_site, [sg_goal, sg_site_scan], [sg_status, sg_nav])
    return sg_goal, loads
