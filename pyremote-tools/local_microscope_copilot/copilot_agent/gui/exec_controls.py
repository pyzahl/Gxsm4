"""copilot_agent/gui/exec_controls.py -- Gradio controls of the plan executor (Execute / Play / Pause / Abort -> STM, live ...

Moved out of microscope_gradio_agent.py (2026-12-21 restructure)."""

from ..constants import (
    PROTECT_CHOICES,
)


def build_agent_exec_controls(gr, backend, ui=None):
    """Build the plan executor controls (Execute / Play / Pause / Abort -> STM, follow-ups, Auto Z, AFM hold) and,
    with ui given, the "Scan watch and plan continuation" accordion (live scan plot, coverage map, curiosity,
    LLM advisor), and wire all events to the backend.

    Must be called inside an open Gradio Blocks context. Without ui only the executor accordion is built and the
    hyperjump plan gets no goal.

    Args:
        gr (module): the gradio module.
        backend (MicroscopeGradioBackend): backend with the agent mixins (agent_plan, agent_exec_next, agent_play,
            agent_pause, agent_live_tick, agent_map_image, checkpoint_answer, goal_set_curiosity, ...).
        ui (dict[str, gradio.Component] | None, optional): components of the other tabs used as inputs/outputs:
            "sgoal" (goal dropdown), "folder", "scen", "backend", "live", "goal", "out", "json", "map", and
            optionally "tk_pause", "tk_play" (toolbar buttons) and "cp_btn", "cp_verdict", "cp_comment"
            (checkpoint answer). Defaults to None.

    Returns:
        None.
    """
    with gr.Accordion("Execute (approve each step)", open=True):
        gr.Markdown("Uses the GUI control level and gates. **Level-1** steps (stop/start scan, frame, geometry, tip move) "
                    "can run on auto-confirm. **Level-2** steps (AFM mode, Z approach, slow scan) always need a click. "
                    "**Abort -> STM** retracts like Shift-F3 at any time. If you start or stop a scan or change "
                    "bias, setpoint or the frame in GXSM, the agent pauses by itself until you hand back.")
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
            ex_end = gr.Textbox(value="", label="Session end (HH:MM, empty = none)", max_lines=1,
                                info="then the agent stops its own scan, returns to STM and pauses; your own scans are "
                                     "left alone. Press Enter to set; cleared by a restart")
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
    ex_next.click(backend.agent_exec_click, [ex_arm, ex_auto], [ex_msg, ex_plan])
    ex_end.submit(backend.agent_set_session_end, ex_end, ex_msg)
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
                    "(red: hazard > 3.5 A, cyan: chain, yellow: island/cluster, white: dot, orange: dip mound, grey: flat Au island) and "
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
