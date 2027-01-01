"""copilot_agent/sequence.py -- operator sequences: one steering line, executed item by item.

Example (steering box): ``stop; tune; hyperjump; continue`` -- any commands, any order, any number.

The commands (names, aliases, descriptions) come from agent/knowledge/sequence_commands.md, a markdown table
that is also read by the language model turning plain speech into commands; it is re-read when it changes. Each
row names a **skill** -- one of SEQ_SKILLS below, implemented here; rows with an unknown skill are ignored, so the
markdown can rename and describe, but never invent an instrument action.

Skill kinds: 'action' (runs once: stop_scan, to_stm, new_site), 'plan' (builds an agent plan and runs its steps:
tip_check, co_pick, level_check, hyperjump, afm_here; done when the plan has finished and the scan / file guard
is over),
'watch' (auto_z and the adaptive AFM jobs quiet / creep / ring_test / afm_image, skills/adaptive.py),
'tune' (tip fine tune until the tip has recovered), 'end' (continue_plan: hand back to the goal plan).

The sequence is driven by the scan-watch tick (agent_live_tick -> _ag_seq_tick): it executes the pending plan's
steps like auto-confirm does (same control level / Arm / lock / XY gates), so it needs Scan watch on, Arm agent
actions and auto-confirm. Waits for a switch or a click go on by themselves; a stopped step or a plan that cannot
be made stops the sequence ('seq resume' continues, 'seq cancel' / PAUSE drops it). Everything is in the ledger.
"""
import os
import re
import time

from .common import _goal_ok
from .constants import (
    AFM_DETECT_BIAS_V, AFM_PIXEL_A, APPROACH_MAX_PM, APPROACH_PEAK_N, APPROACH_PEAK_PA, APPROACH_STEP_PM, CONTINUE_AFTER_S, HERE,
)

SEQ_FILE = os.path.join(HERE, "agent", "knowledge", "sequence_commands.md")
SEQ_SKILLS = {"stop_scan": "action", "to_stm": "action", "new_site": "action", "bias": "action", "current": "action",
              "tip_tune": "tune", "auto_z": "watch",
              "start_scan": "plan", "zoom": "plan", "survey": "plan", "tip_check": "plan", "co_pick": "plan",
              "level_check": "plan", "afm_mode": "plan", "hyperjump": "plan", "afm_here": "plan",
              "quiet": "watch", "creep": "watch", "ring_test": "watch", "afm_image": "watch",
              "continue_plan": "end"}
SEQ_ARG_SKILLS = {"zoom", "bias", "current"}                      # these take an argument
SEQ_JOBS = ("quiet", "creep", "ring_test", "afm_image")          # skills/adaptive.py
SEQ_OPT_ARG_SKILLS = {"level_check", "afm_image"}                              # these may take one
SEQ_NO_SCAN_WAIT = {"start_scan", "level_check", "afm_mode", *SEQ_JOBS}     # done when the plan is done (scan may run on)
# bias / setpoint guards: defaults; the values come from the "guard | value" table of sequence_commands.md,
# clamped to the hard bounds (an edit can tighten or loosen a guard, but never switch it off)
GUARD_DEFAULTS = {"min_bias_mV": 20.0, "min_current_pA": 1.0, "max_closer_factor": 10.0,
                  "max_z_noise_A": 0.35, "max_creep_pm_h": 10.0, "height_step_A": 0.15, "max_below_min_A": 0.45,
                  "afm_guard_pA": 330.0, "afm_guard_lifts": 4.0, "afm_bias_mV": -7.0, "afm_level_nA": 0.3}
GUARD_BOUNDS = {"min_bias_mV": (5.0, 1000.0), "min_current_pA": (0.1, 50.0), "max_closer_factor": (1.5, 100.0),
                "max_z_noise_A": (0.05, 0.6), "max_creep_pm_h": (1.0, 50.0), "height_step_A": (0.05, 0.2),
                "max_below_min_A": (0.0, 0.6), "afm_guard_pA": (50.0, 400.0), "afm_guard_lifts": (0.0, 6.0),
                "afm_bias_mV": (-10.0, 10.0), "afm_level_nA": (0.05, 0.3)}
SEQ_TICK_MIN_S = 4.0          # the sequence logic runs at most every 4 s (goal state file reads)
SEQ_MAX_TUNE_PLANS = 8        # tune plans per 'tune' item before the sequence asks the operator
_SEQ_CACHE = {"mtime": None, "cmds": {}, "problems": [], "guards": dict(GUARD_DEFAULTS)}


def sequence_commands():
    """The sequence commands from agent/knowledge/sequence_commands.md (re-read when the file changes).

    Returns:
        tuple: (cmds, problems) -- cmds (dict[str, dict]): command name -> {"aliases": list[str] (incl. the name),
            "skill": str (a key of SEQ_SKILLS), "what": str, "done": str, "needs": str}, in table order;
            problems (list[str]): rows that were ignored (unknown skill, duplicate alias) or a missing file.
    """
    try:
        mt = os.path.getmtime(SEQ_FILE)
    except OSError:
        return {}, [f"{SEQ_FILE} missing"]
    if mt == _SEQ_CACHE["mtime"]:
        return _SEQ_CACHE["cmds"], _SEQ_CACHE["problems"]
    cmds, problems, seen, guards = {}, [], {}, dict(GUARD_DEFAULTS)
    for ln in open(SEQ_FILE, encoding="utf-8"):
        c = [x.strip() for x in ln.strip().strip("|").split("|")]
        if ln.lstrip().startswith("|") and len(c) >= 2 and c[0] in GUARD_DEFAULTS:   # guard table row
            lo, hi = GUARD_BOUNDS[c[0]]
            try:
                v = float(c[1])
            except ValueError:
                problems.append(f"guard {c[0]}: '{c[1]}' is not a number -- default {GUARD_DEFAULTS[c[0]]} kept")
                continue
            if not lo <= v <= hi:
                problems.append(f"guard {c[0]} = {v} outside the hard bounds {lo} .. {hi} -- clamped")
            guards[c[0]] = min(hi, max(lo, v))
            continue
        if not ln.lstrip().startswith("|") or len(c) < 6 or c[0].lower() in ("command", "") or set(c[0]) <= set("-: "):
            continue
        if len(c) == 6:                                    # older table without the argument column
            c = c[:3] + ["-"] + c[3:]
        name, skill = c[0].lower(), c[2].lower()
        if skill not in SEQ_SKILLS:
            problems.append(f"'{name}': unknown skill '{skill}' (known: {', '.join(SEQ_SKILLS)})")
            continue
        al = [name] + [a.strip().lower() for a in c[1].split(",") if a.strip()]
        dup = [a for a in al if a in seen]
        if dup:
            problems.append(f"'{name}': alias {dup} already used by '{seen[dup[0]]}' -- ignored")
            al = [a for a in al if a not in seen]
        for a in al:
            seen[a] = name
        cmds[name] = {"aliases": al, "skill": skill, "arg": c[3], "what": c[4], "done": c[5], "needs": c[6]}
    _SEQ_CACHE.update(mtime=mt, cmds=cmds, problems=problems, guards=guards)
    return cmds, problems


def sequence_guards():
    """The bias / setpoint guard values from sequence_commands.md (defaults where missing), clamped to GUARD_BOUNDS.

    Returns:
        dict: {"min_bias_mV": float, "min_current_pA": float, "max_closer_factor": float}.
    """
    sequence_commands()
    return dict(_SEQ_CACHE["guards"])


def seq_label(name):
    """Short label of a command for the status line.

    Args:
        name (str): command name.

    Returns:
        str: the command's "what it does" text up to the first ':' / '(' (or the name).
    """
    w = (sequence_commands()[0].get(name) or {}).get("what") or name
    return re.split(r"[:(]", w)[0].strip()


def parse_sequence(text):
    """Parse a steering line into sequence commands with their arguments.

    Separators: ';', ',', ' then ', '->'. A leading 'seq' / 'sequence' word is optional. Each part starts with a
    command name or alias (the longest one that fits, whole words); the rest of the part is its argument (only for
    the skills in SEQ_ARG_SKILLS, which need one).

    Args:
        text (str): the operator's line, e.g. "stop; zoom #3; bias 80 mV; tune; continue".

    Returns:
        tuple: (items, args, unknown) -- items (list[str]): command names in order; args (list[str]): their
            arguments ("" for none); unknown (list[str]): parts that match no command, or with a missing /
            unexpected argument (empty when the line is valid).
    """
    cmds = sequence_commands()[0]
    t = re.sub(r"^\s*(seq|sequence)\s*:?\s*", "", (text or "").strip())
    parts = [p.strip(" .") for p in re.split(r";|,(?!\s*\d)|\bthen\b|->", t) if p.strip(" .")]
    al = sorted(((a, k) for k, v in cmds.items() for a in v["aliases"]), key=lambda x: -len(x[0]))
    items, args, unknown = [], [], []
    for p in parts:
        pl = p.lower()
        hit = next(((a, k) for a, k in al if pl == a or pl.startswith(a + " ")), None)
        if not hit:
            unknown.append(p)
            continue
        arg = p[len(hit[0]):].strip()
        needs = cmds[hit[1]]["skill"] in SEQ_ARG_SKILLS
        opt = cmds[hit[1]]["skill"] in SEQ_OPT_ARG_SKILLS
        if needs and not arg:
            unknown.append(f"{p} (needs: {cmds[hit[1]]['arg']})")
        elif arg and not (needs or opt):
            unknown.append(f"{p} ('{hit[1]}' takes no argument)")
        else:
            items.append(hit[1])
            args.append(arg)
    return items, args, unknown


def commands_md():
    """The command list as Markdown for the steering reply ('seq help').

    Returns:
        str: one line per command: name (aliases) -- what it does; needs.
    """
    cmds, problems = sequence_commands()
    L = [f"- `{k}{(' <' + v['arg'] + '>') if v.get('arg') not in ('', '-', None) else ''}` "
         f"({', '.join(v['aliases'][1:4])}) -- {v['what']}"
         + (f"; needs: {v['needs']}" if v["needs"] not in ("", "-") else "") for k, v in cmds.items()]
    if problems:
        L += ["", "_Ignored rows in sequence_commands.md: " + "; ".join(problems) + "_"]
    return "\n".join(L)


class SequenceMixin:
    """Operator sequences (steering 'stop; tune; hyperjump; continue'), executed by the scan-watch tick."""

    # ---- steering entry ----
    def agent_seq_command(self, goal, text):
        """Start, resume or cancel a sequence from the steering box.

        Args:
            goal (str): selected goal.
            text (str): "stop; tune; hyperjump; continue" (start), "seq resume", "seq cancel" / "seq stop" or
                "seq" (status).

        Returns:
            tuple: (message, handled) -- message (str): Markdown reply; handled (bool): False when the line is not
                a valid sequence (the steering box keeps the text).
        """
        low = (text or "").strip().lower()
        if low in ("seq help", "sequence help", "seq list", "commands"):
            return "**Sequence commands** (any order, `;` between them):\n\n" + commands_md(), True
        if low in ("seq", "sequence", "seq status"):
            return self._ag_seq_status_md() or "No sequence running.", True
        if low in ("seq cancel", "seq stop", "cancel sequence", "stop sequence"):
            return self._ag_seq_cancel("operator: cancelled"), True
        if low in ("seq resume", "resume sequence"):
            sq = getattr(self, "_ag_seq", None)
            if not sq:
                return "No sequence to resume.", True
            sq["blocked"], sq["idle_since"], sq["waiting"] = None, None, None
            self._ag_handback()
            self._ag_live_state()["user_stopped"] = None
            return "**Sequence resumed.** " + self._ag_seq_status_md(), True
        items, args, unknown = parse_sequence(text)
        cmds0 = sequence_commands()[0]
        for x, a in zip(items, args):                          # argument errors now, not when the command's turn comes
            if a and cmds0[x]["skill"] == "level_check" and isinstance(self._ag_seq_level_rotation(a), str):
                unknown.append(f"{x} {a} ({self._ag_seq_level_rotation(a)})")
        if unknown or not items:
            return (f"Not a sequence: unknown command(s) {', '.join(repr(u) for u in unknown) or '(none)'}. "
                    "Known commands (any order, `;` between them; list in agent/knowledge/sequence_commands.md):\n\n"
                    + commands_md()), False
        self._ag_seq = {"goal": goal, "items": items, "args": args, "i": 0, "started": False, "blocked": None,
                        "idle_since": None,
                        "t": time.time(), "t_tick": 0.0, "n_plans": 0, "item_t": time.time()}
        self._ag_live_state()["user_stopped"] = None           # the operator's instruction = hand back to the agent
        self._ag_handback()
        self._ag_ledger({"kind": "seq_start", "items": items, "text": text}, goal=goal)
        need = []
        if not getattr(self, "_ag_watch_on", False):
            need.append("Scan watch on")
        if not getattr(self, "_ag_armed", False):
            need.append("Arm agent actions")
        if not getattr(self, "_ag_auto", False):
            need.append("auto-confirm")
        cmds = sequence_commands()[0]
        sks = {cmds[x]["skill"] for x in items}
        if "tip_tune" in sks and not getattr(self, "_ag_dip_auto", False):
            need.append("'auto-approve fine-tune dips' (else each dip waits for your click)")
        if "hyperjump" in sks and not getattr(self, "_ag_allow_xy", False):
            need.append("'Allow XY coarse motion' (before the hyperjump item)")
        return ("**Sequence started:** " + " -> ".join(f"{n + 1}. {seq_label(x)}" + (f" ({args[n]})" if args[n] else "")
                                                 for n, x in enumerate(items))
                + (f"\n\n**Needs:** {', '.join(need)}." if need else "")
                + "\n\nPAUSE or `seq cancel` stops it; progress shows in the status panel."), True

    # ---- state ----
    def _ag_seq_active(self):
        """Whether a sequence is running.

        Returns:
            bool: True while an operator sequence has items left.
        """
        sq = getattr(self, "_ag_seq", None)
        return bool(sq and sq["i"] < len(sq["items"]))

    def _ag_seq_cancel(self, why):
        """Drop the running sequence and record why.

        Args:
            why (str): reason (ledger / reply).

        Returns:
            str: Markdown reply.
        """
        sq = getattr(self, "_ag_seq", None)
        if not sq:
            return "No sequence running."
        self._ag_seq = None
        self._ag_job_off()
        self._ag_ledger({"kind": "seq_end", "items": sq["items"], "done": sq["i"], "why": why}, goal=sq["goal"])
        self._ag_seq_end = why
        return f"**Sequence stopped** after {sq['i']}/{len(sq['items'])} items ({why})."

    def _ag_seq_status_md(self):
        """One status line of the running sequence.

        Returns:
            str: Markdown line ("" without a sequence).
        """
        sq = getattr(self, "_ag_seq", None)
        if not sq:
            return ""
        parts = []
        for n, x in enumerate(sq["items"]):
            lab = x + (f" {sq['args'][n]}" if sq.get("args") and sq["args"][n] else "")
            parts.append(f"~~{lab}~~" if n < sq["i"] else (f"**{lab}**" if n == sq["i"] else lab))
        s = "**Sequence:** " + " -> ".join(parts)
        if sq.get("blocked"):
            s += f"\n\n**Sequence stopped:** {sq['blocked']} (fix it, then `seq resume`; `seq cancel` drops it)"
        elif sq.get("waiting"):
            s += f"\n\n**Sequence waits for you:** {sq['waiting']} (it goes on by itself)"
        return s

    def agent_status_md(self, compact=False):
        """Status panel with the running sequence on top (wraps AgentLoopMixin.agent_status_md).

        Args:
            compact (bool, optional): passed through. Defaults to False.

        Returns:
            str: Markdown status.
        """
        base = super().agent_status_md(compact)
        s = self._ag_seq_status_md()
        return (s + "\n\n" + base) if s else base

    def agent_pause(self):
        """PAUSE also stops a running sequence (wraps AgentLoopMixin.agent_pause).

        Returns:
            tuple: the outputs of AgentLoopMixin.agent_pause.
        """
        if self._ag_seq_active():
            self._ag_seq_cancel("operator: PAUSE")
        return super().agent_pause()

    # ---- driver (scan-watch tick) ----
    def _ag_seq_block(self, why, soft=False):
        """Record what the sequence waits for (once per reason).

        Args:
            why (str): what the sequence waits for.
            soft (bool, optional): a switch or a click the operator gives (Arm / auto-confirm / Allow XY / a
                level-2 click): the sequence goes on by itself once it is given. False = a failure (stopped step,
                no plan): advancing stops until 'seq resume'. Defaults to False.

        Returns:
            str: Markdown message for the tick.
        """
        sq = self._ag_seq
        if sq.get("why_logged") != why:
            sq["why_logged"] = why
            self._ag_ledger({"kind": "seq_wait", "item": sq["items"][sq["i"]], "why": why, "soft": soft},
                            goal=sq["goal"])
        if not soft:
            sq["blocked"] = why
        sq["waiting"] = why
        return f"**Sequence waits:** {why}"

    def _ag_seq_next_item(self, note):
        """Finish the current item and move on.

        Args:
            note (str): result of the finished item (ledger).

        Returns:
            None.
        """
        sq = self._ag_seq
        it = sq["items"][sq["i"]]
        self._ag_ledger({"kind": "seq_item_done", "item": it, "note": note}, goal=sq["goal"])
        sq.update(i=sq["i"] + 1, started=False, idle_since=None, n_plans=0, item_t=time.time(), blocked=None,
                  waiting=None)
        if sq["i"] >= len(sq["items"]):
            self._ag_ledger({"kind": "seq_end", "items": sq["items"], "done": sq["i"], "why": "completed"},
                            goal=sq["goal"])
            self._ag_seq = None
            self._ag_seq_end = "completed"                       # read by the job supervisor (job.py)

    def _ag_seq_pump(self, sq):
        """Run the pending plan's next steps (auto-confirm rules); stop the sequence on a stopped step.

        Args:
            sq (dict): the running sequence.

        Returns:
            str | None: message, or None when there was nothing to run.
        """
        pl = getattr(self, "_agent_plan", None)
        if not pl or pl["next"] >= len(pl["steps"]):
            return None
        nxt = pl["steps"][pl["next"]]
        if not self._ag_step_auto(nxt):
            return self._ag_seq_block(self._ag_wait_reason(nxt, True) or f"step '{nxt['title']}' needs your click",
                                      soft=True)
        n0, nlog = pl["next"], len(pl["log"])
        msg, _ = self.agent_exec_next(True, True)
        # stopped (gate, error, stop), also after earlier steps of the same pass went well -> no blind retries
        if pl["next"] == n0 or (len(pl["log"]) > nlog and " STOPPED: " in pl["log"][-1][:40]):
            n1 = pl["next"]
            return self._ag_seq_block(f"step {n1 + 1} '{pl['steps'][n1]['title'][:60]}' stopped: {msg[-200:]}")
        return msg

    def _ag_seq_tick(self):
        """Advance the running sequence (called by agent_live_tick, at most every SEQ_TICK_MIN_S).

        Returns:
            str | None: message for the agent panel, or None (nothing to do / no sequence).
        """
        sq = getattr(self, "_ag_seq", None)
        if not sq or sq["i"] >= len(sq["items"]) or self.runner.dry_run:
            return None
        if time.time() - sq["t_tick"] < SEQ_TICK_MIN_S:
            return None
        sq["t_tick"] = time.time()
        if sq.get("blocked"):
            return None
        tk = getattr(self, "_ag_takeover", None)
        if tk:                                         # also covers the commands that do not go through the executor
            return self._ag_seq_block(f"you have control ({tk['why']}) -- `seq resume` hands back")
        sq["waiting"] = None
        if not (getattr(self, "_ag_armed", False) and getattr(self, "_ag_auto", False)):
            return self._ag_seq_block("tick 'Arm agent actions' and auto-confirm", soft=True)
        if getattr(self, "microscope_operation_owner", None):
            return None                                # a step is running: wait for it
        goal, it = sq["goal"], sq["items"][sq["i"]]
        arg = (sq.get("args") or [""] * len(sq["items"]))[sq["i"]]
        cmd = sequence_commands()[0].get(it)
        if not cmd:
            return self._ag_seq_block(f"command '{it}' is no longer in sequence_commands.md")
        sk = cmd["skill"]
        st = self._ag_live_state()
        pl = getattr(self, "_agent_plan", None)
        plan_pending = bool(pl and pl["next"] < len(pl["steps"]))
        import spm_goals as G

        # ---- actions: run once ----
        if sk == "stop_scan":
            r = self.run_microscope_operation("agent: sequence stop scan",
                                              lambda: self.runner.call_gxsm("stopscan", name="agent_seq_stopscan"))
            if isinstance(r, dict) and r.get("blocked"):
                return None                            # operation lock busy: next tick
            self._agent_plan = None                    # the old plan does not continue
            self._ag_started_t = time.time()           # our own stop: not the operator's
            st["user_stopped"], st["finished_t"] = None, None
            self._ag_seq_next_item("scan stopped, pending plan dropped")
            return "**Sequence:** scan stopped."
        if sk == "to_stm":
            m, _ = self.agent_abort_to_stm(True)
            self._agent_plan = None
            self._ag_seq_next_item(f"back to STM: {str(m)[:120]}")
            return "**Sequence:** back to STM. " + str(m)[:200]
        if sk == "new_site":
            m = self.agent_new_site(goal)
            self._ag_seq_next_item("new site")
            return "**Sequence:** " + str(m)[:300]
        if sk in ("bias", "current"):
            ok, m = self._ag_seq_set_gap(sk, arg)
            if not ok:
                return self._ag_seq_block(m)
            self._ag_seq_next_item(m)
            return "**Sequence:** " + m

        if plan_pending:                               # the current command's plan: run its next steps
            return self._ag_seq_pump(sq)
        if sq["started"] and st.get("scanning") and sk not in SEQ_NO_SCAN_WAIT:
            sq["idle_since"] = None
            return None                                # this command's scan (zoom, re-measure, pickup): wait for it
        if sq["started"] and sk not in SEQ_NO_SCAN_WAIT:
            sq["idle_since"] = sq["idle_since"] or time.time()
            if time.time() - sq["idle_since"] < CONTINUE_AFTER_S:   # > the file guard: the new scan is ingested
                return None

        # ---- tip fine tune: plans until the tip has recovered ----
        if sk == "tip_tune":
            if not sq["started"]:
                G.set_tip_flag(goal, "degraded", "operator sequence: tip fine tune at a clean spot")
                sq["started"] = True
            op = (G.load_state(goal).get("tip_operator") or {}).get("state")
            if sq["n_plans"] and op not in ("degraded", "tuning"):
                self._ag_seq_next_item(f"tip recovered (tip state now {op or 'auto'})")
                return "**Sequence:** tip tune done."
            if sq["n_plans"] >= SEQ_MAX_TUNE_PLANS:
                return self._ag_seq_block(f"{sq['n_plans']} tune plans and the tip is still {op}: judge it "
                                          "(Set tip state ok / degraded), then `seq resume`")
            m, _ = self.goal_plan_next(goal)
            pl = getattr(self, "_agent_plan", None)
            if not pl or pl["next"] >= len(pl["steps"]) or not str(pl.get("kind", "")).startswith("tip"):
                self._agent_plan = pl if pl and str(pl.get("kind", "")).startswith("tip") else None
                return self._ag_seq_block(f"no tip-tune plan was made (playbook: {m[:200]})")
            sq["n_plans"] += 1
            sq["idle_since"] = None
            return "**Sequence (tune):** " + m[:300] + "\n\n" + (self._ag_seq_pump(sq) or "")

        # ---- auto Z (AFM): switch on, done when it has stopped by itself ----
        if sk == "auto_z":
            az = getattr(self, "_ag_autoz", None) or {}
            if not sq["started"]:
                m, _ = self.agent_autoz(True, True)
                if not (getattr(self, "_ag_autoz", None) or {}).get("on"):
                    return self._ag_seq_block(f"auto Z did not start: {str(m)[:200]}")
                sq["started"] = True
                return "**Sequence (auto Z):** " + str(m)[:300]
            if az.get("on"):
                return None
            self._ag_seq_next_item("auto Z finished: " + str((az.get("log") or ["?"])[-1])[:150])
            return "**Sequence:** auto Z done."

        # ---- adaptive AFM jobs: started once, done when the job has ended (skills/adaptive.py) ----
        if sk in SEQ_JOBS:
            if not sq["started"]:
                nxt = sq["items"][sq["i"] + 1] if sq["i"] + 1 < len(sq["items"]) else None
                keep = bool(nxt) and (sequence_commands()[0].get(nxt) or {}).get("skill") in (
                    "ring_test", "afm_image", "auto_z", "afm_here")
                why = self._ag_job_start(sk, arg, keep)
                if why:
                    return self._ag_seq_block(f"{it}: {why}")
                sq["started"] = True
            self._ag_job_tick()
            j = self._ag_job
            if j["on"]:
                return f"**Sequence ({it}):** {j['msg']}" if j["msg"] else None
            sq["started"] = False                      # 'seq resume' after a failure starts the job again
            if not j.get("success"):
                return self._ag_seq_block(f"{it}: {j['msg'] or 'dropped'}")
            self._ag_seq_next_item(j["msg"])
            return f"**Sequence:** {it} done: {j['msg']}"

        # ---- plan commands: build once, run, done when finished ----
        if SEQ_SKILLS.get(sk) == "plan":
            if sq["started"]:
                self._ag_seq_next_item(f"{sk} plan finished")
                return f"**Sequence:** {it} done."
            if sk == "hyperjump" and not getattr(self, "_ag_allow_xy", False):
                return self._ag_seq_block("tick 'Allow XY coarse motion' for the hyperjump", soft=True)
            if sk == "level_check" and not st.get("scanning"):
                return self._ag_seq_block("level check needs a running scan", soft=True)
            folder = getattr(self, "_ag_folder", None)
            if sk == "start_scan":
                self._agent_plan = {"kind": "start", "steps": [{"title": "Start scan", "level": 1, "auto": True,
                                                                 "fn": self._ag_step_start}],
                                    "next": 0, "log": [], "target": None, "goal": goal}
                m = "start scan"
            elif sk == "zoom":
                tg = self._ag_seq_target(goal, arg)
                if isinstance(tg, str):
                    return self._ag_seq_block(tg)
                xy, L, label = tg
                sq["last_target"] = xy
                m, _ = self.agent_plan("zoom", None, margin_frac=0.0, range_A=round(max(60.0, 1.5 * L), 1),
                                       center=xy, goal=goal)
                m = f"{label}: " + str(m)
            elif sk == "survey":
                m = self._ag_seq_survey_plan(goal)
                if m.startswith("!"):
                    return self._ag_seq_block(m[1:])
            elif sk == "afm_mode":
                if (self._ag_afm_state() or {}).get("afm"):
                    self._ag_seq_next_item("already in AFM mode")
                    return "**Sequence:** already in AFM mode."
                P = []
                if sq.get("last_target"):                      # after a zoom: tip onto that molecule first
                    c = sq["last_target"]
                    P.append({"title": f"Stop scan and move the tip onto the molecule ({c[0]:.0f}, {c[1]:.0f}) A",
                              "level": 1, "auto": True, "fn": lambda c=c: self._ag_step_tip_to_target(c)})
                    P.insert(0, {"title": f"AFM pixel ({AFM_PIXEL_A} A/px) in the same frame", "level": 1,
                                 "auto": True, "fn": self._ag_step_afm_pixels})
                g_ = sequence_guards()
                P += [{"title": "AFM mode (as Shift-F4 / sf4.py, agent copy): Z ref = averaged Z, fast-return 3, "
                                f"bias {g_['afm_bias_mV']:g} mV, current-level {g_['afm_level_nA']:g} nA; refused when "
                                f"Z is not quiet (> {g_['max_z_noise_A']:g} A)", "level": 2, "auto": False,
                       "fn": self._ag_step_afm_mode},
                      {"title": f"Lower Z in {APPROACH_STEP_PM:.0f} pm steps through the dF minimum, then back to it; stop at "
                                f"{APPROACH_PEAK_N} peak current readings > {APPROACH_PEAK_PA:.0f} pA or at the limiter plateau; never "
                                "below the "
                                f"Shift-F4 start - {APPROACH_MAX_PM:.0f} pm", "level": 2, "auto": False,
                       "fn": self._ag_step_z_approach}]
                self._agent_plan = {"kind": "afm_mode", "steps": P, "next": 0, "log": [],
                                    "target": sq.get("last_target"), "goal": goal}
                m = ("STM -> AFM: AFM-mode step and Z approach (level 2: click *Execute next step* for each; the "
                     "sequence goes on after them)")
            elif sk == "hyperjump":
                m, _ = self.agent_plan_hyperjump(goal)
            elif sk == "tip_check":
                m, _ = self.agent_plan_tip_check(goal, folder)
            elif sk == "co_pick":
                m, _ = self.agent_plan_co_pick(goal, folder)
            elif sk == "afm_here":
                m, _ = self.agent_afm_here(goal)
            else:                                      # level_check: a one-step plan on the running scan
                rot = self._ag_seq_level_rotation(arg)
                if isinstance(rot, str):
                    return self._ag_seq_block(rot)
                if rot is False:
                    t_, fn = ("Level check + correction (learned sign) on the running scan",
                              lambda g=goal: self._ag_step_level_check(g))
                else:
                    t_ = ("Level the other axis on the fly: rotation " + ("current - 90" if rot is None else
                          f"{rot:+.0f}") + " deg, 32 lines, level, rotation back")
                    fn = (lambda g=goal, r=rot: self._ag_step_level_rotated(g, r))
                self._agent_plan = {"kind": "level", "steps": [{"title": t_, "level": 1, "auto": True, "fn": fn}],
                                    "next": 0, "log": [], "target": None, "goal": goal}
                m = t_
            pl = getattr(self, "_agent_plan", None)
            if not pl or pl["next"] >= len(pl["steps"]):
                return self._ag_seq_block(f"no {it} plan was made: {str(m)[:200]}")
            sq["started"], sq["idle_since"] = True, None
            return f"**Sequence ({it}):** " + str(m)[:300] + "\n\n" + (self._ag_seq_pump(sq) or "")

        # ---- end: hand back to the goal plan ----
        if sk == "continue_plan":
            self._ag_seq_next_item("handed back to the goal plan")
            if _goal_ok(goal):
                m, _ = self.goal_plan_next(goal)
                pump = self._ag_seq_pump_plain()
                return "**Sequence done -> goal plan:** " + m[:300] + ("\n\n" + pump if pump else "")
            return "**Sequence done.**"
        return None

    # ---- argument helpers ----
    def _ag_seq_target(self, goal, arg):
        """Resolve a zoom target: '#N' (live picture), 'Pnn' (candidate), 'Onn' (operator target) or 'x y [size]'.

        Args:
            goal (str): goal name.
            arg (str): the command's argument.

        Returns:
            tuple | str: (xy [x, y] world A, size_A float, label str), or an error message (str).
        """
        import spm_goals as G
        a = (arg or "").strip()
        m = re.match(r"^#\s*(\d+)$", a)
        if m:
            o = next((o for o in self._ag_live_state().get("live_ids") or [] if o["n"] == int(m.group(1))), None)
            if not o:
                return f"no object #{m.group(1)} in the current live picture"
            return o["xy"], max(60.0, float(o.get("length_A") or 60.0) * 1.2), f"live #{o['n']} ({o['kind']})"
        m = re.match(r"^([pPoO])\s*(\d+)$", a)
        if m:
            cid = f"{m.group(1).upper()}{int(m.group(2))}"
            st = G.load_state(goal)
            if cid.startswith("P"):
                c = (st.get("candidates") or {}).get(cid)
                if not c:
                    return f"unknown candidate {cid}"
                return c["xy"], float(c.get("length_A") or 100.0), f"candidate {cid}"
            tg = next((x for x in st.get("operator_targets") or [] if x["id"] == cid), None)
            if not tg:
                return f"unknown operator target {cid}"
            return tg["xy"], float(tg.get("length_A") or 100.0), f"target {cid}"
        m = re.match(r"^([-\d.]+)[\s,]+([-\d.]+)(?:\s+([-\d.]+))?$", a)
        if m:
            return [float(m.group(1)), float(m.group(2))], float(m.group(3) or 100.0), "position"
        return f"zoom target '{a}' not understood (#N, Pnn, Onn or x y [size] in A)"

    @staticmethod
    def _ag_seq_level_rotation(arg):
        """Rotation for a 'level' command argument.

        Args:
            arg (str): "" (current fast axis), "y" / "slow" / "other" / "x" (the other axis: current - 90 deg) or an
                angle in deg (that rotation, e.g. "-90", "90 deg").

        Returns:
            bool | float | None | str: False = no rotation (level the current fast axis); None = current - 90 deg;
                float = that rotation in deg; str = error message.
        """
        a = (arg or "").strip().lower().replace("deg", "").replace("°", "").strip()
        if not a:
            return False
        if a in ("y", "x", "slow", "other", "other axis", "slow axis", "both"):
            return None
        try:
            return float(a)
        except ValueError:
            return f"level '{arg}' not understood: `level`, `level y` (other axis, -90 deg on the fly) or `level -90`"

    def _ag_seq_survey_plan(self, goal):
        """Plan the goal map's next survey frame (spm_navigation.next_survey_frame with the playbook's survey params).

        Args:
            goal (str): goal name.

        Returns:
            str: plan message, or "!" + the reason when no survey frame is left / no goal map.
        """
        import spm_goals as G
        if not _goal_ok(goal):
            return "!survey needs a goal (its map)"
        pb = G.load_playbook(goal)[0] or {}
        stp = next((s_ for s_ in pb.get("steps") or [] if s_.get("do") == "survey"), None) or {}
        a = G._action({"id": "SEQ_survey", "do": "survey", "title": "operator sequence: next survey frame",
                       "params": dict(stp.get("params") or {})}, None, G.load_state(goal))
        if a.get("action") != "survey" or not a.get("target_xy_A"):
            return "!" + str(a.get("question") or a.get("nav") or "no survey frame left")
        p = a.get("params") or {}
        self._agent_last = {"proposal": {"action": "rescan_patch", "parameters": {"center_xy_A": a["target_xy_A"]}},
                            "context": {"objects": []}, "valid": True, "goal": goal}
        m, _ = self.agent_plan("survey", p.get("pixel_A", 0.5), range_A=p.get("range_A"), margin_frac=0.0,
                               center=a["target_xy_A"], goal=goal)
        return f"{a.get('nav') or 'next survey frame'}: {m}"

    def _ag_seq_set_gap(self, which, arg):
        """Set the STM bias or current setpoint with the guards (sequence_commands.md, 'Bias / current guards').

        Guards: Level-1 limits; STM only (not constant-height AFM); |bias| >= min_bias_mV; setpoint >=
        min_current_pA; the gap conductance (setpoint / |bias|) may rise at most max_closer_factor x per command
        (values from the guard table of sequence_commands.md, see sequence_guards()).

        Instrument: reads bias / setpoint; sets one of them (set_bias / set_current, control level 1 + arm).

        Args:
            which (str): "bias" or "current".
            arg (str): value with unit, e.g. "80 mV", "0.1 V", "10 pA", "0.02 nA".

        Returns:
            tuple: (ok, message) -- ok (bool): set; message (str): result or the guard that refused it.
        """
        lim = self.safety_limits()
        gd = sequence_guards()
        min_v, min_i, max_k = gd["min_bias_mV"] / 1000.0, gd["min_current_pA"] / 1000.0, gd["max_closer_factor"]
        af = self._ag_afm_state() or {}
        if af.get("error"):
            return False, f"{which} not changed: AFM / STM state not readable ({af['error'][:80]})"
        if af.get("afm"):
            return False, f"{which} not changed: constant-height AFM -- run `stm` first (AFM-mode safety rule)"
        v0 = self._ag_get("dsp-fbs-bias")
        i0 = self._ag_get("dsp-fbs-mx0-current-set")            # nA
        if v0 is None or i0 is None:
            return False, f"{which} not changed: bias / setpoint not readable"
        if which == "bias":
            v1 = self.resolve_voltage_target_V(f"bias {arg}", current_refname="dsp-fbs-bias")
            if v1 is None:
                return False, f"bias '{arg}' not understood (e.g. 80 mV, 0.1 V)"
            i1 = i0
            if abs(v1) > lim["level1_max_abs_bias_V"]:
                return False, f"bias {v1:+.3f} V outside the Level-1 limit +-{lim['level1_max_abs_bias_V']} V"
            if abs(v1) < max(min_v, AFM_DETECT_BIAS_V):
                why = ("tip far too close under feedback" if min_v >= AFM_DETECT_BIAS_V else
                       f"below {AFM_DETECT_BIAS_V * 1000:.0f} mV the copilot takes the scan for constant-height AFM")
                return False, (f"bias {v1 * 1000:+.0f} mV below {max(min_v, AFM_DETECT_BIAS_V) * 1000:.0f} mV in STM "
                               f"({why}); constant-height AFM goes via `afm`")
        else:
            i1 = self.resolve_current_target_nA(f"current {arg}", "dsp-fbs-mx0-current-set")
            if i1 is None:
                return False, f"current '{arg}' not understood (e.g. 10 pA, 0.02 nA)"
            v1 = v0
            if i1 > lim["level1_max_current_nA"]:
                return False, (f"setpoint {i1 * 1000:.0f} pA above the Level-1 limit "
                               f"{lim['level1_max_current_nA'] * 1000:.0f} pA")
            if i1 < min_i:
                return False, f"setpoint {i1 * 1000:.1f} pA below {min_i * 1000:.1f} pA"
        g0, g1 = abs(i0) / max(abs(v0), 1e-6), abs(i1) / max(abs(v1), 1e-6)
        if g1 > max_k * g0:
            return False, (f"{which} not changed: the gap conductance would rise {g1 / g0:.0f}x (> {max_k:g}x per "
                           "command, sequence_commands.md) -- split it into smaller steps")
        r = self.set_bias(v1, arm=True) if which == "bias" else self.set_current(i1, "nA", arm=True)
        if isinstance(r, dict) and (r.get("blocked") or r.get("error") or r.get("cancelled")):
            return False, f"{which} not changed: {str(r)[:160]}"
        return True, (f"bias {v0 * 1000:+.0f} -> {v1 * 1000:+.0f} mV" if which == "bias" else
                      f"setpoint {i0 * 1000:.1f} -> {i1 * 1000:.1f} pA")

    def _ag_seq_pump_plain(self):
        """Start the first step of a freshly made goal plan on auto-confirm (after the sequence has ended).

        Returns:
            str | None: executor message, or None if the first step waits (not auto-capable) or there is no plan.
        """
        pl = getattr(self, "_agent_plan", None)
        if pl and pl["next"] < len(pl["steps"]) and self._ag_step_auto(pl["steps"][pl["next"]]):
            return self.agent_exec_next(True, True)[0]
        return None
