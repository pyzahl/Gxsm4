"""copilot_agent/gui/goals_tab.py -- Universal goals: agent/goals/<goal>/goal.md (operator's text), discussions/*.md ...

Moved out of microscope_gradio_agent.py (2026-12-21 restructure)."""
import datetime as dt
import os
import shutil
import time

from ..constants import (
    METHODS, MODEL_VRAM_MB, VRAM_LIMIT_MB,
)
from ..common import _goal_ok, latest_session_folder, vram_used_mb


class GoalGuiMixin:
    """Universal goals: agent/goals/<goal>/goal.md (operator's text), discussions/*.md (chat with the local agent or
    a large model), plan.md (drafted by the agents, edited and saved by the operator; the code runs its steps),
    refs/ (attached images, structures, documents), notebook/ledger/state (evidence)."""

    # ---- curiosity detours (operator setting per goal, stored in the goal state) ----
    def goal_set_curiosity(self, goal, mode, max_per_day, max_min):
        """Store the curiosity-detour setting of a goal (spm_goals.set_curiosity) and invalidate the goal cache.

        Args:
            goal (str): goal name; "(none)" or empty = no goal.
            mode (str | None): "off", "look" or "look+afm"; None/empty = "off".
            max_per_day (float | int | str | None): max detours per 24 h; None or "" = keep the stored value.
            max_min (float | int | str | None): max minutes per detour (>= 5); None or "" = keep the stored value.

        Returns:
            str: Markdown status line (see _curiosity_line), or an error / "choose a goal first" message.
        """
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
        """Fill the curiosity controls from the stored setting of the selected goal.

        Args:
            goal (str): goal name; "(none)" or empty = no goal.

        Returns:
            tuple: Gradio outputs [cu_mode, cu_n, cu_min, cu_msg]: gr.update for the mode dropdown (str), the max
            detours / 24 h number (int) and the max minutes per detour number (float), then the Markdown status line
            (str). Without a goal: three empty gr.update() and "".
        """
        import gradio as gr
        import spm_goals as G
        if not _goal_ok(goal):
            return gr.update(), gr.update(), gr.update(), ""
        cfg = G.curiosity_cfg(goal)
        return (gr.update(value=cfg["mode"]), gr.update(value=cfg["max_per_day"]), gr.update(value=cfg["max_min"]),
                self._curiosity_line(cfg))

    @staticmethod
    def _curiosity_line(cfg):
        """Format the curiosity setting as a one-line Markdown status.

        Args:
            cfg (dict): spm_goals.curiosity_cfg() result with "mode" (str), "max_per_day" (int), "max_min"
                (float, minutes) and "today" (int, detours in the last 24 h).

        Returns:
            str: Markdown status line.
        """
        if cfg["mode"] == "off":
            return "Curiosity off: the plan stays on the goal."
        return (f"**Curiosity {cfg['mode']}:** {cfg['today']}/{cfg['max_per_day']} detours in the last 24 h, "
                f"max {cfg['max_min']:.0f} min each; then back to the plan step.")

    # ---- goal ----
    def goal_choices(self):
        """List the choices of the goal dropdown.

        Returns:
            list[str]: "(none)" followed by the goal names under agent/goals/ (spm_goals.list_goals()).
        """
        import spm_goals as G
        return ["(none)"] + G.list_goals()

    def goal_create(self, name):
        """Create a new goal folder with a goal.md template (spm_goals.create_goal) and select it.

        Args:
            name (str | None): short name of the new goal (sanitised by spm_goals.safe_name).

        Returns:
            tuple: Gradio outputs [sg_goal, sg_status, sg_text]:
                - gr.update: goal dropdown with refreshed choices and the new goal selected (empty update if no name).
                - str: Markdown status message.
                - str: content of the new goal.md ("" if no name was given).
        """
        import gradio as gr
        import spm_goals as G
        if not (name or "").strip():
            return gr.update(), "Enter a short name for the new goal.", ""
        n = G.create_goal(name)
        return gr.update(choices=self.goal_choices(), value=n), f"Goal **{n}** created. Describe it below and save.", \
            open(G.goal_path(n, "goal.md")).read()

    def goal_load(self, goal):
        """Everything the goal panel shows when a goal is selected.

        Args:
            goal (str): goal name; "(none)" or empty = no goal.

        Returns:
            tuple: Gradio outputs [sg_text, sg_plan, sg_disc, sg_chat, sg_verdict]:
                - str: goal.md text.
                - str: plan.md text ("" if no plan).
                - gr.update: discussion dropdown (choices = discussion files, value = current discussion).
                - list[dict]: chat messages of the current discussion ({"role": "user"|"assistant", "content": str}).
                - gr.update: verdict dropdown (the plan's verdicts or ["confirmed", "not seen", "unclear"],
              last one selected).
                Without a goal: empty strings, empty dropdown updates and [].
        """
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
        """Save goal.md of a goal, keeping the previous version in history/goal.<timestamp>.md.

        Args:
            goal (str): goal name; "(none)" or empty = no goal.
            txt (str): new goal.md content (Markdown).

        Returns:
            str: status message.
        """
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
        """Make a discussion the current one of the goal (stored in the goal state) and show its messages.

        Args:
            goal (str): goal name; "(none)" or empty = no goal.
            disc (str | None): discussion file name, e.g. "001-discussion.md".

        Returns:
            list[dict]: chat messages ({"role", "content"}) of the discussion; [] without goal or discussion.
        """
        import spm_goals as G
        if not _goal_ok(goal) or not disc:
            return []
        st = G.load_state(goal)
        st["discussion"] = disc
        G.save_state(goal, st)
        return G.discussion_messages(goal, disc)

    def goal_disc_new(self, goal, title):
        """Start a new discussion file for the goal and select it.

        Args:
            goal (str): goal name; "(none)" or empty = no goal.
            title (str | None): discussion title; empty = "discussion".

        Returns:
            tuple: Gradio outputs [sg_disc, sg_chat, sg_dtitle]: gr.update of the discussion dropdown (new file
            selected), [] (empty chat), "" (clears the title box).
        """
        import gradio as gr
        import spm_goals as G
        if not _goal_ok(goal):
            return gr.update(), [], ""
        fn = G.new_discussion(goal, title or "discussion")
        return gr.update(choices=G.list_discussions(goal), value=fn), [], ""

    def goal_chat_turn(self, goal, disc, msg, who, backend):
        """One discussion turn: log the operator's message and, unless it is a note, get the answer of the local or
        the large model (spm_goals.chat).

        The local model runs on the GPU only if the backend is not a CPU one and VRAM in use + MODEL_VRAM_MB stays
        within VRAM_LIMIT_MB; otherwise on the CPU.

        Args:
            goal (str): goal name; "(none)" or empty = no goal.
            disc (str | None): discussion file name (None = current discussion).
            msg (str | None): the operator's message.
            who (str): "local" (local agent), "large" (online large model) or "note" (log only, no answer).
            backend (str): reasoning backend choice (one of constants.BACKENDS); only "CPU" in it matters.

        Returns:
            tuple: Gradio outputs [sg_chat, sg_in]: chat messages (list[dict]) and the new input box text
            ("" after a turn; the unchanged msg without a goal, with [] as chat).
        """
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
        """Attach uploaded files and/or a pasted image to the goal's references (spm_goals.add_ref); each attachment is
        also announced in the discussion.

        Args:
            goal (str): goal name; "(none)" or empty = no goal.
            disc (str | None): discussion file name; made the current discussion if given.
            files (list[str | object] | None): uploaded file paths (or file objects with a .name path).
            pasted (str | object | None): pasted/uploaded image path (or file object with .name).
            note (str | None): what the attachment is (stored with each reference).

        Returns:
            tuple: Gradio outputs [sg_status, sg_chat, sg_files, sg_paste, sg_ref_note]:
                - str: Markdown status ("Attached: ..." with file and summary, or why nothing was attached).
                - list[dict]: chat messages of the discussion ([] without a goal).
                - None: clears the file upload.
                - None: clears the pasted image.
                - str: note box content ("" after attaching, else the unchanged note).
        """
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
        """Draft (or revise) plan.md with the local or the large model (spm_goals.draft_plan). The draft is NOT saved.

        Args:
            goal (str): goal name; "(none)" or empty = no goal.
            who (str): "local" or "large".
            backend (str): reasoning backend choice; "CPU" in it runs the local model on the CPU.

        Returns:
            tuple: Gradio outputs [sg_plan, sg_status]: plan text (str; the draft, or the saved plan.md / "" if the
            model failed) and a Markdown status message (str).
        """
        import spm_goals as G
        if not _goal_ok(goal):
            return "", "Choose a goal first."
        gpu = "CPU" not in backend
        txt, msg = G.draft_plan(goal, who=who, gpu=gpu)
        if txt is None:
            return (open(G.goal_path(goal, "plan.md")).read() if os.path.exists(G.goal_path(goal, "plan.md")) else ""), msg
        return txt, f"Draft from the {who} model: {msg}. **Not saved** -- edit it, then 'Save plan'."

    def goal_plan_save(self, goal, txt):
        """Check and save plan.md of a goal (spm_goals.save_plan); the step position restarts at the top.

        Args:
            goal (str): goal name; "(none)" or empty = no goal.
            txt (str): plan.md text (YAML front matter with steps, tests, interrupts + Markdown).

        Returns:
            str: Markdown status ("plan.md saved: <n steps, n interrupts>" or "**Not saved:** <check error>").
        """
        import spm_goals as G
        if not _goal_ok(goal):
            return "Choose a goal first."
        ok, msg = G.save_plan(goal, txt)
        return (f"plan.md saved: {msg}. The step position restarts at the top (steps already met pass again)."
                if ok else f"**Not saved:** {msg}")

    def goal_plan_reload(self, goal):
        """Read the saved plan.md of a goal.

        Args:
            goal (str): goal name; "(none)" or empty = no goal.

        Returns:
            str: plan.md text, or "" without goal or plan.
        """
        import spm_goals as G
        p = G.goal_path(goal, "plan.md") if _goal_ok(goal) else None
        return open(p).read() if p and os.path.exists(p) else ""

    def goal_briefing(self, goal, folder):
        """Write agent/goals/<goal>/briefing.md for a large model used by hand (e.g. Claude Code), spm_goals.briefing.

        Args:
            goal (str): goal name; "(none)" or empty = no goal.
            folder (str | None): session data folder for candidate pictures; empty = running session
                (latest_session_folder()).

        Returns:
            str: Markdown status with the briefing path and how to use it (plus a note if no online large model is
            configured).
        """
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

    def goal_nav_figure(self, goal):
        """Exploration map of the goal: explored area, survey frames, candidates, frontier scores and the next scouting
        frame (spm_navigation.plot).

        Args:
            goal (str): goal name; "(none)" or empty = no goal.

        Returns:
            matplotlib.figure.Figure | None: the map, or None without a goal or on any error.
        """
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

    def goal_targets_from_gxsm(self, goal, ch_ui=1):
        """The operator draws in GXSM: every Rectangle on the scan view -> operator target with exactly that frame;
        a marker inside a rectangle -> its AFM spot candidate (read-only get_object; pixel -> world via the scan
        geometry of that channel). ch_ui: GXSM channel as the operator counts it, 1 = first (get_object is 0-based).

        Reads up to 40 view objects of the channel; rectangles whose centre is within 10 A of a pending/AFM target
        are skipped. In AFM mode the new targets are set to "afm_wait" (no STM zoom queued).

        Args:
            goal (str): goal name; "(none)" or empty = no goal.
            ch_ui (int | float | str | None, optional): GXSM channel number, 1 = first; None/"" = 1. Defaults to 1.

        Returns:
            str: Markdown status: the new operator targets (id, centre and size in world A, marker) and what happens
            next, or why nothing was added (no goal, bad channel, dry run, no new rectangle).
        """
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
            """Convert a scan-view pixel position to world coordinates via the channel's scan geometry.

            Args:
                px (float): pixel x of the GXSM view object.
                py (float): pixel y of the GXSM view object.

            Returns:
                list[float]: [x, y] world position in A, rounded to 0.1 A.
            """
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
        """Mark the current plan step of a goal done by operator check (spm_goals.mark_step_done) and log it in the
        discussion.

        Args:
            goal (str): goal name; "(none)" or empty = no goal.
            comment (str | None): operator comment stored with the step.

        Returns:
            str: status message ("Step <id> marked done ...", "No plan." or "Choose a goal.").
        """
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
        """'P9' = work on P9 next; 'P9 1917 -215 60' = also set its AFM spot (world A) and frame size.

        'zoom x y [length]' adds an operator target at (x, y) world A, zoomed next (length default 100 A). With an
        AFM spot the frame range defaults to 60 A and known hazards are kept outside the frame.

        Args:
            goal (str): goal name; "(none)" or empty = no goal.
            cid (str | None): command text: "<candidate id>", "<candidate id> x y [range]" or "zoom x y [length]"
                (commas allowed as separators; ids are upper-cased).

        Returns:
            str: Markdown status message (focus set, target added, usage hint or error).
        """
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
        """Record the operator's verdict on a candidate in the goal ledger and the discussion.

        Args:
            goal (str): goal name; "(none)" or empty = no goal.
            cid (str | None): candidate id (upper-cased), empty = none ("-").
            verdict (str): verdict text, e.g. "confirmed", "not seen", "unclear" or a plan-defined verdict.
            method (str): method used, one of constants.METHODS (e.g. "STM zoom", "HR-AFM (CO tip)").
            comment (str | None): free-text comment.

        Returns:
            str: status message.
        """
        import spm_goals as G
        self._ag_goal_cache = None
        if not _goal_ok(goal):
            return "Choose a goal."
        cid = (cid or "").strip().upper() or None
        G.add_verdict(goal, cid, verdict, method, comment or "")
        G.discussion_add(goal, "operator", f"(verdict) {cid or '-'}: **{verdict}** by {method}" + (f" -- {comment}" if comment else ""))
        return f"Recorded: {cid or '-'} {verdict} ({method})."

    def goal_new_site(self, goal, start_scan):
        """Operator: a coarse move was done -- start a new site (agent_new_site) and refresh the exploration map.

        Args:
            goal (str): goal name; "(none)" or empty = no goal.
            start_scan (str | None): scan number the new site starts with; empty = now.

        Returns:
            tuple: Gradio outputs [sg_status, sg_nav]: Markdown status (str) and the exploration map
            (matplotlib.figure.Figure | None).
        """
        import spm_goals as G
        if not _goal_ok(goal):
            return "Choose a goal.", None
        return self.agent_new_site(goal, start_scan), self.goal_nav_figure(goal)

    def goal_co_tip(self, goal, on):
        """Record in the goal state whether a CO tip is on now; restarts the CO pickup scan counter.

        Args:
            goal (str): goal name; "(none)" or empty = no goal.
            on (bool): CO tip present.

        Returns:
            str: status message ("" without a goal).
        """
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
        """Set the operator's tip judgement of the goal (spm_goals.set_tip_flag) and log it in the discussion.

        Args:
            goal (str): goal name; "(none)" or empty = no goal.
            state (str): "auto" (measurements decide), "degraded" (fires the plan's tip interrupt) or "ok"
                (overrides the measured flags).
            note (str | None): optional comment.

        Returns:
            str: status message ("" without a goal).
        """
        import spm_goals as G
        if not _goal_ok(goal):
            return ""
        msg = G.set_tip_flag(goal, state, (note or "").strip())
        G.discussion_add(goal, "operator", f"({msg})")
        return msg + (" -- the plan's tip interrupt fires at the next step." if state == "degraded" else "")


def build_goal_controls(gr, backend, ag_folder, ag_backend):
    """Build the "Job planning" accordion (goal, discussion, plan and run tabs: targets, verdicts, new site, CO tip,
    tip state) with the first goal preloaded, and wire its events to the backend.

    Must be called inside an open Gradio Blocks context. Also sets backend._ag_sgoal to the preselected goal.

    Args:
        gr (module): the gradio module.
        backend (MicroscopeGradioBackend): backend with GoalGuiMixin and the agent loop (goal_think, goal_plan_next,
            agent_status_md, agent_set_flag, agent_new_site).
        ag_folder (gradio.Textbox): session data folder box of the advisor (input of briefing and goal_think).
        ag_backend (gradio.Dropdown): reasoning backend dropdown of the advisor (constants.BACKENDS).

    Returns:
        tuple: (sg_goal, loads):
            - gradio.Dropdown: the goal selector.
            - list[gradio.Component]: [sg_text, sg_plan, sg_disc, sg_chat, sg_verdict], the outputs of goal_load.
    """
    import spm_goals as G
    import spm_library as LIB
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
            with gr.Tab("Notes"):
                gr.Markdown("**What the agent learned itself.** It reads these notes as advice; they never change a rule or a limit. "
                            "Please confirm good ones and mark wrong ones.")
                sg_notes = gr.Markdown(value=LIB.notes_md())
                with gr.Row():
                    sg_note_in = gr.Textbox(label="Number (n3), or a new note in your words", scale=3)
                    sg_note_ok = gr.Button("Confirm", scale=1)
                    sg_note_bad = gr.Button("Wrong", scale=1)
                    sg_note_add = gr.Button("Add as new note", scale=1)
                    sg_note_load = gr.Button("Reload", scale=1)
                sg_conf = gr.Checkbox(value=G.confidential(), label="Confidential mode: nothing is sent to an external model")
                sg_conf_md = gr.Markdown(value=G.external_summary())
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
    def _note(word, text):
        """Run one note command and show the notes.

        Args:
            word (str): "ok", "wrong" or " " (new note).
            text (str): note number or text.

        Returns:
            tuple[str, str, str]: (notes table, reply, emptied input box).
        """
        msg = backend.agent_library_command(f"note {word} {text}".replace("  ", " ")) if word and (text or "").strip() else ""
        return LIB.notes_md(), msg, ""

    def _conf(on):
        """Switch the confidential mode.

        Args:
            on (bool): wanted state.

        Returns:
            tuple[bool, str]: (state that is really set, what was sent so far).
        """
        md = backend.agent_library_command("confidential " + ("on" if on else "off"))
        return G.confidential(), md
    sg_note_ok.click(lambda t: _note("ok", t), sg_note_in, [sg_notes, sg_status, sg_note_in])
    sg_note_bad.click(lambda t: _note("wrong", t), sg_note_in, [sg_notes, sg_status, sg_note_in])
    sg_note_add.click(lambda t: _note(" ", t), sg_note_in, [sg_notes, sg_status, sg_note_in])
    sg_note_load.click(lambda: (LIB.notes_md(), G.confidential(), G.external_summary()), None, [sg_notes, sg_conf, sg_conf_md])
    sg_conf.input(_conf, sg_conf, [sg_conf, sg_conf_md])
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
