"""copilot_agent/job.py -- jobs in plain words: "see the marked spot, get a CO tip, make the best AFM image".

Sentence -> **job card** (what, where, size; shown to the operator) -> ``job go`` -> Olli works on it until the image is
there, with progress lines, and stops only when no safe option is left. Or a **watch** job: it only looks at a scan
the operator runs, never touches anything and reports.

Who decides what:
- The place comes from a GXSM rectangle, an object number or numbers in the sentence, never from a model.
- The work is done by the known sequence commands only (sequence.py, skills/adaptive.py) with all their gates and guards.
- After a failure the first answer is a coded rule. If it did not help, the local model chooses among the remaining
  options of that failure, then the external model (model_router.py), then the coded order goes on.
- ``job go`` is the operator's consent for the two AFM steps (AFM mode, Z approach) of this job, which else need a click
  each. It does not cover dips, pulses or coarse moves; those keep their own switches.
- The operator acts (scan, setting, PAUSE, own sequence) -> the job holds and sends nothing until ``job resume``."""
import math
import os
import re
import threading
import time

import spm_library as LIB

from .constants import HERE, VRAM_LIMIT_MB
from .model_router import ModelRouter, clean

JOB_DIR = os.path.join(HERE, "gui_outputs", "jobs")
SIZE_MIN_A, SIZE_MAX_A, SIZE_DEFAULT_A, MAX_SPOTS = 20.0, 80.0, 50.0, 4
MAX_TRIES = 12                # sequence lines per spot
WAIT_S = 1200.0               # the 'wait' option
ASK_TIMEOUT_S = 1500.0        # no model answer by then: coded rule
REPORT_S = 1800.0             # a progress line at least this often
WATCH_REPORT_S = 900.0
AFM_WORDS = r"\b(afm|df image|bond|constant height)\b"
WATCH_WORDS = r"\b(watch|monitor|keep an eye|observe)\b"
MARK_WORDS = r"\b(marked|mark|rectangle|box|selected)\b"
DO_WORDS = r"\b(make|take|get|scan|image|prepare|adjust|zoom|measure|do|run)\b"

# failure class: (pattern in the stop reason, options in coded order). Options are explained in OPTIONS.
FAILURES = [
    ("operator", r"you have control|operator", []),
    ("noise", r"not quiet", ["wait", "retry"]),
    ("creep", r"creep", ["wait", "retry"]),
    ("no_rings", r"no rings", ["retry", "copick", "tune"]),
    ("no_minimum", r"no df minimum|minimum / target|approach floor|current flat|not over the molecule", ["retry", "tune", "copick"]),
    ("current", r"stopped \(|current above|sign of life|no current reading|a lift did not", ["smaller", "copick", "tune"]),
    ("co_judge", r"your judgement|no copick plan|pickup scans without", ["go_on", "tune"]),
    ("tune", r"tune plans|tip-tune plan", ["go_on", "wait"]),
    ("flaws", r"steps from guard lifts", ["smaller"]),
    ("setup", r"control level|unknown|not understood|no zoom plan|dry run", []),
]
# what a question about a failure needs to know (topics of spm_library)
KIND_TOPICS = {"no_rings": ("co", "afm"), "co_judge": ("co",), "tune": ("tip",), "no_minimum": ("afm", "tip"), "unexpected": ("afm", "co")}
OPTIONS = {
    "retry": "the same image steps again (zoom, creep, quiet, AFM, ring test, image)",
    "wait": "wait 20 minutes in STM, then the image steps again",
    "copick": "one scan to pick up a new CO molecule on clean ground, then the image steps again",
    "tune": "gentle tip work on clean metal far away, a new CO, then the image steps again",
    "smaller": "the image steps again with a smaller image (less risk from tall or conducting spots)",
    "go_on": "go on to the image steps; the ring test shows whether the tip is good enough",
}


# ---- pure functions ---------------------------------------------------------
def rule_card(sentence, targets):
    """Understand a sentence without a model.

    Args:
        sentence (str): the operator's words.
        targets (list[dict]): known places: id, xy (world A), w, h (A), from "mark" | "object" | "candidate".

    Returns:
        dict: task ("afm_image" | "watch" | "unclear"), target (id, "xy" or None), xy (if numbers were given), size_A
        (float | None), tip_work (bool), question (str).
    """
    s = " " + (sentence or "").lower() + " "
    c = {"task": "unclear", "target": None, "xy": None, "size_A": None,
         "tip_work": bool(re.search(r"\btip\b", s)) and not re.search(r"\b(no|not|don.?t|without)\b[^.;,]*\b(tip work|tip|dip)", s),
         "question": ""}
    m = re.search(r"(?<![\d.])(\d{2,3}(?:\.\d+)?)\s*(?:a|å|angstrom)(?:\s*(?:x|by)\s*\d+\s*(?:a|å)?)?\b(?!\s*/)", s)
    if m and SIZE_MIN_A <= float(m.group(1)) <= SIZE_MAX_A:
        c["size_A"] = float(m.group(1))
    ids = {str(t["id"]).lower(): t["id"] for t in targets}
    named = [ids[w.replace(" ", "")] for w in re.findall(r"#\s*\d+|\b[op]\d+\b", s) if w.replace(" ", "") in ids]
    missing = [w for w in re.findall(r"#\s*\d+|\b[op]\d+\b", s) if w.replace(" ", "") not in ids]
    xy = re.search(r"\(?\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*\)?", s)
    marks = [t["id"] for t in targets if t.get("from") == "mark"]
    if named:
        c["target"] = named[0]
    elif xy:
        c["target"], c["xy"] = "xy", [float(xy.group(1)), float(xy.group(2))]
    elif re.search(MARK_WORDS, s) and marks:
        c["target"] = marks[-1]
    afm, watch = bool(re.search(AFM_WORDS, s)), bool(re.search(WATCH_WORDS, s))
    own = bool(re.search(r"\b(i am|i'm|i will|my)\b[^.;]*\b(afm|scan|image)\b", s))
    if watch and (own or not (afm and re.search(DO_WORDS, s))) and not c["target"]:
        c["task"] = "watch"
    elif afm and not own:
        c["task"] = "afm_image"
        if missing:
            c.update(target=None, question=f"I do not know {missing[0]}. Which place do you mean?")
        elif not c["target"]:
            c["question"] = "Which place? Draw a rectangle in GXSM, or give an object number or x, y."
    return c


def check_card(out, sentence, targets):
    """Check a model's card: only known places and only numbers that the operator gave.

    Args:
        out (dict): model answer.
        sentence (str): the operator's words.
        targets (list[dict]): as for rule_card().

    Returns:
        str: "" or what is wrong.
    """
    if out.get("task") not in ("afm_image", "watch", "unclear"):
        return "unknown task"
    nums = {float(x) for x in re.findall(r"-?\d+(?:\.\d+)?", sentence)}
    t = out.get("target")
    if t not in (None, "", "xy") and t not in [x["id"] for x in targets]:
        return f"invented place {t}"
    if t == "xy":
        try:
            if not all(float(v) in nums for v in out["xy"]) or len(out["xy"]) != 2:
                return "position not in the sentence"
        except (KeyError, TypeError, ValueError):
            return "position not readable"
    if out.get("size_A") is not None:
        try:
            if float(out["size_A"]) not in nums or not SIZE_MIN_A <= float(out["size_A"]) <= SIZE_MAX_A:
                return "size not in the sentence or out of range"
        except (TypeError, ValueError):
            return "size not readable"
    if out["task"] == "afm_image" and not t and not out.get("question"):
        return "no place and no question"
    if out["task"] == "unclear" and not out.get("question"):
        return "unclear without a question"
    return ""


def card_prompt(sentence, targets, rule, rev=False):
    """Prompt: sentence -> card.

    Args:
        sentence (str): the operator's words.
        targets (list[dict]): known places.
        rule (dict): what the coded rules understood.
        rev (bool, optional): list the places in reverse order. Defaults to False.

    Returns:
        str: prompt.
    """
    T = [f"- {t['id']}: {dict(mark='rectangle drawn by the operator', object='object in the live picture').get(t.get('from'), 'known spot')}"
         f", centre ({t['xy'][0]:.0f}, {t['xy'][1]:.0f}) A, {t['w']:.0f} x {t['h']:.0f} A" for t in targets]
    return "\n".join([
        "You help a scanning probe microscope (STM and AFM with a CO molecule on the tip). Turn the operator's sentence "
        "into a job card. You do not control anything; the operator confirms the card.", "",
        f"Sentence: \"{sentence}\"", "", "Known places (the last rectangle is the newest):", *(T[::-1] if rev else T or ["- none"]), "",
        "Tasks: 'afm_image' = the assistant itself prepares the tip and makes an AFM image at one place. 'watch' = the "
        "operator runs the scan, the assistant only looks. 'unclear' = anything else, with a question.",
        "Use only places from the list, or target 'xy' with numbers that are in the sentence. Never invent a place or a "
        "size. If the place is missing, ask.", "",
        f"Coded rules understood: task {rule['task']}, target {rule['target']}. They can be wrong.", "",
        'Answer with one JSON object: {"task": "...", "target": "id, xy or null", "xy": [x, y] or null, "size_A": number or null, '
        '"tip_work": true if tip preparation is allowed, "question": "short question or empty", "confidence": 0 to 1, '
        '"need_help": true if you are not able to judge this}'])


def classify(why):
    """Failure class of a stop reason.

    Args:
        why (str): reason from the sequence.

    Returns:
        tuple[str, list[str]]: (class, options in coded order); ("unexpected", ["retry"]) if nothing fits.
    """
    for name, pat, opts in FAILURES:
        if re.search(pat, (why or "").lower()):
            return name, list(opts)
    return "unexpected", ["retry"]


def choice_prompt(facts, options, rev=False):
    """Prompt: failure -> one of the safe options.

    Args:
        facts (dict): numbers and history.
        options (list[str]): allowed options.
        rev (bool, optional): reverse order. Defaults to False.

    Returns:
        str: prompt.
    """
    return "\n".join([
        "You advise an assistant that makes constant-height AFM images with a CO tip (qPlus sensor, low temperature). "
        "A step failed. Choose the next step. All options are safe; time is not critical, a good CO tip is valuable, "
        "and a tip is not touched while outside noise could be the cause.", "",
        "Facts:", *[f"- {k}: {v}" for k, v in facts.items()], "", "Options:",
        *[f"- {o}: {OPTIONS[o]}" for o in (options[::-1] if rev else options)], "",
        'Answer with one JSON object: {"choice": "one option name", "why": "one sentence", "confidence": 0 to 1, '
        f'"need_help": true if you are not able to judge this, {LIB.NOTE_ASK}}}'])


def spots_for(xy, w, h, size=None):
    """Image positions that cover a place.

    Args:
        xy (Sequence[float]): centre in A.
        w (float): width in A.
        h (float): height in A.
        size (float | None, optional): wanted image size in A. Defaults to None (from the place).

    Returns:
        tuple[list[list[float]], float]: (centres, image size in A); more than MAX_SPOTS -> only the centre.
    """
    if size:
        return [[float(xy[0]), float(xy[1])]], float(size)
    nx, ny = (max(1, math.ceil(v / SIZE_MAX_A)) for v in (w, h))
    if nx * ny > MAX_SPOTS:
        return [[float(xy[0]), float(xy[1])]], SIZE_MAX_A
    s = min(SIZE_MAX_A, max(SIZE_MIN_A, w / nx, h / ny))
    return [[round(xy[0] + (i - (nx - 1) / 2) * w / nx, 1), round(xy[1] + (k - (ny - 1) / 2) * h / ny, 1)]
            for k in range(ny) for i in range(nx)], round(s)


def watch_findings(a):
    """What the running AFM image shows, from the live analysis.

    Args:
        a (dict): live_view st["afm"].

    Returns:
        list[str]: findings in plain words.
    """
    out = []
    if (a.get("lift_pct") or 0) > 0.2:
        out.append(f"the current limit lifted the tip in {a['lift_pct']:.1f} % of the points (up to {a.get('lift_max_A') or 0:.2f} A): "
                   "too close or a conducting spot")
    f0, f1 = a.get("dF_bg_first_Hz"), a.get("dF_bg_last_Hz")
    if f0 is not None and f1 is not None and abs(f1 - f0) > 0.3:
        out.append(f"background dF went from {f0:.2f} to {f1:.2f} Hz: the distance drifts")
    if abs(a.get("dF_row_step_Hz") or 0) > 0.5:
        out.append(f"dF step of {a['dF_row_step_Hz']:+.2f} Hz at row {a.get('dF_row_step_row')}: the tip may have changed, check the CO")
    q = a.get("quality") or {}
    if q.get("verdict"):
        out.append(f"image judge (opinion only): {q['verdict']}")
    return out


# ---- the job --------------------------------------------------------------------
class JobMixin:
    """Job card, supervisor and watch job; driven by the scan-watch tick."""

    # ---- steering ----
    def agent_job_command(self, goal, text):
        """'job <sentence>', 'job go', 'job', 'job resume', 'job cancel', 'job watch'.

        Args:
            goal (str): selected goal.
            text (str): the line.

        Returns:
            tuple[str, bool]: (Markdown reply, handled).
        """
        t = re.sub(r"^\s*job\s*:?\s*", "", text or "", flags=re.I).strip()
        low, o = t.lower(), getattr(self, "_ag_order", None)
        if low in ("", "status"):
            return self._ag_order_md() or "No job. Type `job` and what you want, e.g. *job AFM of the marked spot*.", True
        if low in ("go", "start", "yes", "ok"):
            return self._ag_order_go(), True
        if low in ("cancel", "stop", "end", "drop"):
            return self._ag_order_cancel("operator: cancelled"), True
        if low in ("resume", "continue"):
            if not o or o["state"] != "hold":
                return "No job to resume.", True
            self._ag_handback()
            self._ag_live_state()["user_stopped"] = None
            self._ag_order_say(o, "You handed back. I start again with an overview of the place.")
            o.update(state="run", phase="look", sq=None, spot_look=True)
            return self._ag_order_md(), True
        if o and o["state"] in ("run", "hold", "watch"):
            return "A job is active. `job cancel` first, or `job` for its state.", False
        return self._ag_order_card(goal, t), True

    def _ag_order_targets(self, goal):
        """Places the operator can mean.

        Args:
            goal (str): goal name.

        Returns:
            list[dict]: id, xy, w, h, from.
        """
        import spm_goals as G
        st, out = G.load_state(goal), []
        for cid, c in list((st.get("candidates") or {}).items())[-30:]:
            if c.get("xy"):
                L = float(c.get("length_A") or 60)
                out.append({"id": cid, "xy": c["xy"], "w": L, "h": L, "from": "candidate"})
        for o in self._ag_live_state().get("live_ids") or []:
            L = float(o.get("length_A") or 50)
            out.append({"id": f"#{o['n']}", "xy": o["xy"], "w": L, "h": L, "from": "object"})
        for t in st.get("operator_targets") or []:
            w, h = t.get("size_A") or [t.get("length_A") or 50.0] * 2
            out.append({"id": t["id"], "xy": t["xy"], "w": float(w), "h": float(h), "from": "mark"})
        return out

    def _ag_router(self):
        """The model router (created on first use).

        Returns:
            ModelRouter: router.
        """
        r = getattr(self, "_ag_router_obj", None)
        if r is None:
            def room(need_mb):
                """Is there free memory for a model on this PC?

                Args:
                    need_mb (int): graphics memory the model needs (MB).

                Returns:
                    str: "" = yes, else the reason why not.
                """
                from spm_advisor import MIN_MEM_AVAIL_GB, _mem_avail_gb
                from .common import vram_used_mb
                m, v = _mem_avail_gb(), vram_used_mb()
                if m is not None and m < MIN_MEM_AVAIL_GB:
                    return f"only {m:.0f} GB memory free"
                return "" if v is not None and v + need_mb <= VRAM_LIMIT_MB else f"graphics memory too full ({v} MB used)"
            r = self._ag_router_obj = ModelRouter(room)
        return r

    def _ag_order_ask(self, o, q):
        """Ask the models in the background.

        Args:
            o (dict): job.
            q (dict): question for ModelRouter.ask().

        Returns:
            None.
        """
        box = {"t": time.time(), "res": None}
        q = dict(q, job=o["id"], names=[o["goal"]])

        def run():
            """Thread body: an error counts as no answer."""
            try:
                box["res"] = self._ag_router().ask(q)
            except Exception as e:
                box["res"] = {"answer": None, "by": "coded rule", "trail": [str(e)[:120]]}
        o["ask"] = box
        threading.Thread(target=run, name="job-ask", daemon=True).start()

    @staticmethod
    def _ag_order_answer(o):
        """The finished answer of the last question.

        Args:
            o (dict): job.

        Returns:
            dict | None: router result; None while it is still thinking.
        """
        a = o["ask"]
        if a["res"] is None and time.time() - a["t"] < ASK_TIMEOUT_S:
            return None
        o["ask"] = None
        n = (a["res"] or {}).get("sent")
        if n is not None:
            o["sent"] = [o.get("sent", [0, 0])[0] + 1, o.get("sent", [0, 0])[1] + n]
        return a["res"] or {"answer": None, "by": "coded rule", "trail": ["no answer in time"]}

    def _ag_order_card(self, goal, sentence):
        """Sentence -> card. The coded rules answer at once; a model is asked only when they are not sure.

        Instrument: 'marked' without a known mark reads the GXSM rectangles.

        Args:
            goal (str): goal name.
            sentence (str): the operator's words.

        Returns:
            str: Markdown reply.
        """
        note = ""
        if re.search(MARK_WORDS, sentence.lower()) and hasattr(self, "goal_targets_from_gxsm"):
            note = self.goal_targets_from_gxsm(goal)               # a rectangle drawn just now
        T = self._ag_order_targets(goal)
        r = rule_card(sentence, T)
        self._ag_order = o = {"id": time.strftime("%Y%m%d_%H%M%S"), "goal": goal, "sentence": sentence, "state": "card",
                              "targets": T, "card": r, "log": [], "ask": None, "sq": None, "t_say": time.time(), "used": {},
                              "tries": 0, "spot": 0, "phase": "look", "history": [], "results": [], "approved": False}
        self._ag_ledger({"kind": "job", "event": "card", "sentence": sentence, "card": r}, goal=goal)
        if r["task"] == "watch":                                # needs no consent: it only looks
            return self._ag_order_watch_start(o)
        if r["task"] == "afm_image" and r["target"] and not r["question"]:
            return self._ag_order_ready(o, "coded rule")
        o["state"] = "asking"
        self._ag_order_ask(o, {"kind": "card", "key": "target", "check": lambda out: check_card(out, sentence, T),
                               "prompt": lambda rev: card_prompt(sentence, T, r, rev)})
        return ("**I am not sure what you mean and ask the model.** The card comes here in a few minutes. "
                + (r["question"] or "") + (f"\n\n_{note}_" if note else ""))

    def _ag_order_ready(self, o, by):
        """Fill in the card and show it.

        Args:
            o (dict): job.
            by (str): who understood the sentence.

        Returns:
            str: Markdown card.
        """
        c = o["card"]
        t = {"id": "position", "xy": c["xy"], "w": SIZE_DEFAULT_A, "h": SIZE_DEFAULT_A} if c["target"] == "xy" else \
            next(x for x in o["targets"] if x["id"] == c["target"])
        o["spots"], o["size"] = spots_for(t["xy"], t["w"], t["h"], c.get("size_A"))
        o["state"] = "ready"
        big = max(t["w"], t["h"]) > SIZE_MAX_A and len(o["spots"]) == 1
        n = len(o["spots"])
        return (f"**Job card** ({by})\n\n- **What:** AFM image with a CO tip\n- **Where:** {t['id']} at ({t['xy'][0]:.0f}, "
                f"{t['xy'][1]:.0f}) A, {n} image{'s' if n > 1 else ''} of {o['size']:.0f} A"
                + (f". The place is {t['w']:.0f} x {t['h']:.0f} A, I take only the middle" if big else "")
                + f"\n- **Tip work:** CO pickup yes, gentle dips {'yes, if auto-approve dips is on' if c.get('tip_work') else 'no'}"
                "; no pulses, no coarse moves\n- **End:** STM, no scan running\n\n`job go` starts it. This is also your OK "
                "for the AFM mode and Z approach steps of this job. `job cancel` drops it.")

    def _ag_order_go(self):
        """The operator's consent: start the job on the card.

        Returns:
            str: Markdown reply.
        """
        o = getattr(self, "_ag_order", None)
        if not o or o["state"] != "ready":
            return "No job card waits for a start."
        need = [n for n, a in (("Scan watch on", "_ag_watch_on"), ("Arm agent actions", "_ag_armed"), ("auto-confirm", "_ag_auto"))
                if not getattr(self, a, False)]
        if int(getattr(self, "control_level", 0) or 0) < 2:
            need.append("control level 2")
        if need:
            return f"**Not started.** Needed first: {', '.join(need)}. Then `job go` again."
        self._ag_handback()
        self._ag_live_state()["user_stopped"] = None
        o.update(state="run", approved=True, phase="look", t0=time.time())
        self._ag_order_say(o, f"Job started: {len(o['spots'])} image(s) of {o['size']:.0f} A.")
        return self._ag_order_md()

    def _ag_order_cancel(self, why):
        """Drop the job and its sequence; sends nothing to the instrument.

        Args:
            why (str): reason.

        Returns:
            str: Markdown reply.
        """
        o = getattr(self, "_ag_order", None)
        if not o or o["state"] in ("done", "failed", "cancelled"):
            return "No job running."
        if o["sq"] is not None and getattr(self, "_ag_seq", None) is o["sq"]:
            self._ag_seq_cancel(why)
        o.update(state="cancelled", approved=False)
        self._ag_order_say(o, f"Job dropped ({why}).")
        return ("**Job dropped.** Nothing was sent: a running scan goes on, and if it is in AFM, it stays in AFM "
                "(`stm` goes back).")

    # ---- state ----
    def _ag_order_active(self):
        """Whether a job drives the agent (then the goal plan does not continue by itself).

        Returns:
            bool: True while a job runs or holds.
        """
        return (getattr(self, "_ag_order", None) or {}).get("state") in ("run", "hold")

    def _ag_step_auto(self, step):
        """Adds the consent of 'job go' for the AFM steps of the job's own sequence (else as before).

        Args:
            step (dict): plan step.

        Returns:
            bool: True if the step may run without a click.
        """
        if super()._ag_step_auto(step):
            return True
        o, pl = getattr(self, "_ag_order", None), getattr(self, "_agent_plan", None) or {}
        return bool(o and o["state"] == "run" and o["approved"] and not getattr(self, "_ag_takeover", None)
                    and o["sq"] is not None and getattr(self, "_ag_seq", None) is o["sq"]
                    and pl.get("kind") == "afm_mode" and any(step is s for s in pl["steps"]) and not step.get("auto"))

    def agent_pause(self):
        """PAUSE also holds the job.

        Returns:
            tuple: outputs of the base class.
        """
        o = getattr(self, "_ag_order", None)
        if o and o["state"] == "run":
            self._ag_order_hold(o, "you pressed PAUSE")
        return super().agent_pause()

    def _ag_order_hold(self, o, why):
        """Stop working on the job, hands off.

        Args:
            o (dict): job.
            why (str): reason.

        Returns:
            None.
        """
        o.update(state="hold", ask=None)
        self._ag_order_say(o, f"On hold: {why}. I send nothing until you type `job resume`.")

    def _ag_order_say(self, o, text, pic=None):
        """One progress line: status panel, ledger and the report file gui_outputs/jobs/<id>.md.

        Args:
            o (dict): job.
            text (str): plain words.
            pic (str | None, optional): picture path. Defaults to None.

        Returns:
            None.
        """
        o["log"].append(f"{time.strftime('%H:%M')} {text}")
        o["t_say"] = time.time()
        self._ag_ledger({"kind": "job", "event": "progress", "text": text}, goal=o["goal"])
        try:
            os.makedirs(JOB_DIR, exist_ok=True)
            p = os.path.join(JOB_DIR, o["id"] + ".md")
            new = not os.path.exists(p)
            with open(p, "a") as f:
                f.write((f"# Job {o['id']}\n\n> {o['sentence']}\n\n" if new else "")
                        + f"- {time.strftime('%Y-%m-%d %H:%M')} {text}\n" + (f"\n  ![]({pic})\n\n" if pic else ""))
        except OSError:
            pass

    def _ag_order_md(self):
        """The job for the status panel.

        Returns:
            str: Markdown ("" without a job).
        """
        o = getattr(self, "_ag_order", None)
        if not o:
            return ""
        head = {"card": "card", "asking": "asking the model", "ready": "**waits for `job go`**", "run": "working",
                "hold": "**on hold, `job resume` continues**", "watch": "watching your scan", "done": "finished",
                "failed": "**stopped, needs you**", "cancelled": "dropped"}[o["state"]]
        return f"**Job:** {head}\n\n" + "\n".join(f"- {x}" for x in o["log"][-6:])

    def agent_status_md(self, compact=False):
        """Status panel with the job on top.

        Args:
            compact (bool, optional): passed through. Defaults to False.

        Returns:
            str: Markdown.
        """
        base, s = super().agent_status_md(compact), self._ag_order_md()
        return (s + "\n\n" + base) if s else base

    # ---- driver ----
    def _ag_order_line(self, o, line, phase):
        """Start a command line for the job. Does not hand back (only the operator does).

        Args:
            o (dict): job.
            line (str): sequence commands.
            phase (str): job phase while it runs.

        Returns:
            None.
        """
        from .sequence import parse_sequence
        if not line.startswith("stm") and (self._ag_afm_state() or {}).get("afm") is not False:
            line = "stm; " + line                                  # never move or zoom from AFM
        items, args, unknown = parse_sequence(line)
        if unknown or not items:
            return self._ag_order_fail(o, f"command line not valid: {unknown}")
        now = time.time()
        self._agent_plan = None
        self._ag_seq = o["sq"] = {"goal": o["goal"], "items": items, "args": args, "i": 0, "started": False, "blocked": None,
                                  "idle_since": None, "t": now, "t_tick": 0.0, "n_plans": 0, "item_t": now}
        o.update(phase=phase, item=None)
        self._ag_ledger({"kind": "seq_start", "items": items, "text": f"job: {line}"}, goal=o["goal"])

    def _ag_order_image_line(self, o):
        """Zoom ... AFM image at the present spot.

        Args:
            o (dict): job.

        Returns:
            str: command line.
        """
        x, y = o["spots"][o["spot"]]
        return f"zoom {x:.1f} {y:.1f} {o['size']:.0f}; creep; quiet; afm; ringtest; afmimage {o['size']:.0f}; stm"

    def _ag_order_fail(self, o, why):
        """No safe option is left: say so and stop.

        Args:
            o (dict): job.
            why (str): reason.

        Returns:
            None.
        """
        o.update(state="failed", approved=False, why=why)
        self._ag_order_say(o, f"I stop here and need you: {why}" + self._ag_order_sent(o))
        self._ag_order_learn(o)

    @staticmethod
    def _ag_order_sent(o):
        """What this job sent to the external model.

        Args:
            o (dict): job.

        Returns:
            str: one sentence, "" if nothing was sent.
        """
        n = o.get("sent")
        return f" Sent to the external model: {n[0]} question(s) with {n[1]} picture(s)." if n else ""

    def _ag_order_lesson(self, o, helped):
        """Note whether the last choice after a failure helped (counted, no model).

        Args:
            o (dict): job; "last_fix" = (failure class, option).
            helped (bool): an image followed.

        Returns:
            None.
        """
        fix, o["last_fix"] = o.get("last_fix"), None
        if not fix:
            return
        kind, opt = fix
        what = f"Job stopped by '{kind}': '{opt}' ({OPTIONS[opt]}) " + ("was followed by a finished AFM image."
                                                                       if helped else "did not help, the same stop came again.")
        try:
            LIB.add_note(what, KIND_TOPICS.get(kind, ("afm",))[0], f"job {o['id']}")
        except OSError:
            pass

    def _ag_order_learn(self, o):
        """After a job with problems: ask the local model once, in the background, for lessons; they become own notes.

        Args:
            o (dict): job that has ended.

        Returns:
            None.
        """
        if not o["history"]:
            return
        facts = {"end": o["state"], "why": clean(o.get("why") or "", [o["goal"]])[:300], "steps": " | ".join(o["history"][-12:]),
                 "images": [{k: r.get(k) for k in ("h", "mol_Hz", "lifts")} for r in o["results"] if isinstance(r, dict)]}
        text = LIB.learn_prompt(facts)
        router = self._ag_router()

        def run():
            """Thread body: no answer, no note."""
            try:
                r = router.ask({"job": o["id"], "kind": "learn", "local_only": True, "prompt": lambda rev: text,
                                "check": lambda out: "" if isinstance(out.get("notes"), list) else "no list"})
                got = [LIB.add_note(x.get("text"), x.get("topic"), f"job {o['id']}, {r['by']}", str(facts))
                       for x in ((r.get("answer") or {}).get("notes") or [])[:2] if isinstance(x, dict)]
                n = [f"n{k}" for k, how in got if k and how != "known"]
                if n:
                    self._ag_order_say(o, f"I wrote down what I learned: {', '.join(n)}. See `notes`.")
            except Exception:
                pass
        threading.Thread(target=run, name="job-learn", daemon=True).start()

    def _ag_order_tick(self):
        """Advance the job (called by agent_live_tick before the sequence tick).

        Returns:
            str | None: message for the panel.
        """
        o = getattr(self, "_ag_order", None)
        if not o or self.runner.dry_run:
            return None
        n = len(o["log"])
        if o["state"] == "asking":
            r = self._ag_order_answer(o)
            if r is None:
                return None
            if r["answer"]:
                o["card"] = {**o["card"], **r["answer"], "question": r["answer"].get("question") or ""}
            c = o["card"]
            if c["task"] == "watch":
                return self._ag_order_watch_start(o)
            if c["task"] == "afm_image" and c["target"] and not c["question"]:
                return self._ag_order_ready(o, r["by"])
            o["state"] = "cancelled"
            q = c["question"] or "I did not understand that. Say what to image and where."
            self._ag_order_say(o, f"Question to you: {q}")
            return f"**{q}** Then type the job again."
        if o["state"] == "watch":
            self._ag_order_watch(o)
        elif o["state"] == "run":
            tk = getattr(self, "_ag_takeover", None)
            if tk:
                self._ag_order_hold(o, tk["why"])
            else:
                self._ag_order_step(o)
        return f"**Job:** {o['log'][-1]}" if len(o["log"]) > n else None

    def _ag_order_step(self, o):
        """One step of the supervisor.

        Args:
            o (dict): job.

        Returns:
            None.
        """
        sq, mine = getattr(self, "_ag_seq", None), o["sq"]
        if o["phase"] == "wait":
            if time.time() >= o["wait_until"]:
                self._ag_order_line(o, self._ag_order_image_line(o), "image")
            return
        if o["phase"] == "choose":
            r = self._ag_order_answer(o)
            if r:
                a = r["answer"] or {}
                try:
                    LIB.note_from_answer(a, choice_prompt(o.get("facts") or {}, o["open"]), f"job {o['id']}, {r['by']}")
                except OSError:
                    pass                                        # a full disk must not stop the job
                self._ag_order_do(o, a.get("choice") or o["open"][0], r["by"], a.get("why") or "; ".join(r["trail"])[-160:])
            return
        if mine is None:                                          # start of a spot
            o.update(tries=0, used={})
            self._ag_order_say(o, f"Spot {o['spot'] + 1} of {len(o['spots'])}: first a look for the CO on the tip.")
            return self._ag_order_start_spot(o)
        if sq is not None and sq is not mine:
            return self._ag_order_hold(o, "you started your own command line")
        if sq is mine and not sq.get("blocked"):
            it = sq["items"][sq["i"]]
            if it != o.get("item"):
                o["item"] = it
                self._ag_order_say(o, {"zoom": "STM overview of the spot.", "creep": "Checking how much Z still creeps.",
                                       "quiet": "Checking that Z is quiet.", "afm": "Going to AFM and down to the dF minimum.",
                                       "ringtest": "Ring test: small windows at a few heights.", "stm": "Back to STM.",
                                       "afmimage": "The AFM image is running.", "copick": "Scan to pick up a CO.",
                                       "tune": "Gentle tip work on clean metal."}.get(it, it))
            elif sq.get("waiting") and sq["waiting"] != o.get("wait_said"):
                o["wait_said"] = sq["waiting"]
                self._ag_order_say(o, f"I need you for this: {sq['waiting']}")
            elif time.time() - o["t_say"] > REPORT_S:
                j = getattr(self, "_ag_job", None) or {}
                self._ag_order_say(o, f"Still at '{it}'" + (f": {j['msg']}" if j.get("on") and j.get("msg") else "."))
            return
        if sq is None and getattr(self, "_ag_seq_end", None) != "completed":
            return self._ag_order_hold(o, "the command line was cancelled")
        # ---- the line has ended ----
        why = sq["blocked"] if sq is mine else ""
        item = sq["items"][sq["i"]] if sq is mine else None
        if why:
            self._ag_seq = None                                       # taken over by the job
            self._ag_job_off()
            if classify(why)[0] == "operator":
                return self._ag_order_hold(o, why)
            if (self._ag_afm_state() or {}).get("afm") is not False and o["phase"] != "safe":
                o["fail"] = (item, why)
                self._ag_order_say(o, f"'{item}' did not work: {clean(why)[:200]} I go back to STM first.")
                return self._ag_order_line(o, "stm", "safe")
            if o["phase"] == "safe":
                return self._ag_order_fail(o, f"back to STM failed: {why[:200]}")
            return self._ag_order_failure(o, item, why)
        if o["phase"] == "safe":
            if (self._ag_afm_state() or {}).get("afm") is not False:
                return self._ag_order_fail(o, "back to STM was sent, but the microscope is not in STM")
            return self._ag_order_failure(o, *o.pop("fail"))
        if o["phase"] == "co":
            return self._ag_order_line(o, self._ag_order_image_line(o), "image")
        if o["phase"] == "image":
            self._ag_order_result(o)

    def _ag_order_start_spot(self, o):
        """First line of a spot: with a CO already recorded straight to the image, else one pickup scan (harmless with a CO
        on the tip, and it shows it).

        Args:
            o (dict): job.

        Returns:
            None.
        """
        import spm_goals as G
        if G.load_state(o["goal"]).get("co_tip") or o["results"]:
            return self._ag_order_line(o, self._ag_order_image_line(o), "image")
        return self._ag_order_line(o, "copick", "co")

    def _ag_order_failure(self, o, item, why):
        """Choose what to do after a failed step: coded rule first, models when it did not help.

        Args:
            o (dict): job.
            item (str): failed command.
            why (str): reason.

        Returns:
            None.
        """
        kind, opts = classify(why)
        if (o.get("last_fix") or [None])[0] == kind:
            self._ag_order_lesson(o, False)
        o["tries"] += 1
        o["history"].append(f"{item}: {clean(why, [o['goal']])[:160]}")
        used = o["used"].setdefault(kind, [])
        opts = [x for x in opts if used.count(x) < (3 if x == "wait" else 1)]
        if not (o["card"].get("tip_work") and getattr(self, "_ag_dip_auto", False)):
            opts = [x for x in opts if x != "tune"]
        if o["size"] <= 25:
            opts = [x for x in opts if x != "smaller"]
        if not opts or o["tries"] > MAX_TRIES:
            return self._ag_order_fail(o, f"'{item}' failed ({clean(why)[:200]}) and I have no safe option left.")
        o["open"], o["fail_kind"] = opts, kind
        if kind != "unexpected" and (not used or len(opts) == 1):
            return self._ag_order_do(o, opts[0], "coded rule", why)
        j = getattr(self, "_ag_job", None) or {}
        facts = {"failed step": item, "reason": clean(why, [o["goal"]])[:300], "kind": kind,
                 "already tried for this": ", ".join(used) or "nothing", "attempt": f"{o['tries']} of {MAX_TRIES}",
                 "image size": f"{o['size']:.0f} A", "earlier steps": " | ".join(o["history"][-6:]),
                 "last ring test (height A from dF minimum, contrast Hz, guard lifts)": [
                     (r.get("h"), r.get("mol_Hz"), r.get("lifts")) for r in j.get("results") or [] if isinstance(r, dict) and "h" in r]}
        o["phase"], o["facts"] = "choose", facts
        import spm_goals as G
        self._ag_order_say(o, f"'{item}' failed again: {clean(why)[:160]} I ask the model what is best.")
        pics = [r["png"] for r in (j.get("results") or [])[-1:] if isinstance(r, dict) and r.get("png")]
        topics, question = KIND_TOPICS.get(kind, ("afm",)), choice_prompt(facts, opts)

        def lookup(ask):
            """The local model chooses what it reads first.

            Args:
                ask (Callable[[str], dict]): one call of the local model.

            Returns:
                str: knowledge text for its prompt.
            """
            text, note = LIB.consult(ask, question, topics, 12000, goal=o["goal"], samples=G.load_goal(o["goal"])[0].get("knowledge"),
                                     substrate=G.load_goal(o["goal"])[0].get("substrate"), rules=False)
            LIB.log_read(f"job {o['id']}: {kind}", note)
            return text
        self._ag_order_ask(o, {"kind": kind, "key": "choice", "lookup": lookup,
                               "know": LIB.select(topics, 9000, notes=False, rules=False), "hard": len(used) >= 2, "images": pics,
                               "check": lambda out: "" if out.get("choice") in opts else f"not an option: {out.get('choice')}",
                               "prompt": lambda rev: choice_prompt(facts, opts, rev)})

    def _ag_order_do(self, o, opt, by, why):
        """Carry out one option.

        Args:
            o (dict): job.
            opt (str): key of OPTIONS.
            by (str): who chose it.
            why (str): reason.

        Returns:
            None.
        """
        import spm_goals as G
        if opt not in o["open"]:
            opt = o["open"][0]
        o["used"].setdefault(o["fail_kind"], []).append(opt)
        o["history"].append(f"chosen: {opt}")
        o["last_fix"] = (o["fail_kind"], opt)
        self._ag_ledger({"kind": "job", "event": "decision", "failure": o["fail_kind"], "options": o["open"], "choice": opt,
                         "by": by, "why": str(why)[:300]}, goal=o["goal"])
        self._ag_order_say(o, f"Next: {OPTIONS[opt]} (chosen by {by}). Reason: {clean(why)[:160]}")
        if opt == "wait":
            return o.update(phase="wait", wait_until=time.time() + WAIT_S)
        if opt == "smaller":
            o["size"] = max(25.0, round(0.6 * o["size"]))
        if opt in ("copick", "tune") or (opt == "go_on" and o["fail_kind"] == "co_judge"):
            G.co_pick_count(o["goal"], reset=True)
        line = {"copick": "copick", "tune": "tune; copick"}.get(opt)
        self._ag_order_line(o, line or self._ag_order_image_line(o), "co" if line else "image")

    def _ag_order_result(self, o):
        """The image is there: note it, next spot or end.

        Args:
            o (dict): job.

        Returns:
            None.
        """
        r = ((getattr(self, "_ag_job", None) or {}).get("results") or [{}])[-1]
        o["results"].append(r)
        if not (r.get("lifts") and o["size"] > 30):
            self._ag_order_lesson(o, True)
        lifts = int(r.get("lifts") or 0)
        self._ag_order_say(o, f"AFM image {o['spot'] + 1} of {len(o['spots'])} is done: contrast {1e3 * (r.get('mol_Hz') or 0):.0f} mHz, "
                              f"{lifts} guard lifts." + (" The lifts leave steps in the image." if lifts else ""), r.get("png"))
        if lifts and o["size"] > 30 and "flaws" not in o["used"]:
            return self._ag_order_failure(o, "afmimage", f"{lifts} steps from guard lifts in the image")
        o["spot"] += 1
        if o["spot"] < len(o["spots"]):
            o.update(phase="look", sq=None)
            return
        o.update(state="done", approved=False)
        self._ag_order_say(o, f"Job finished: {len(o['results'])} image(s), back in STM, no scan running." + self._ag_order_sent(o))
        self._ag_order_learn(o)

    # ---- watch only ----
    def _ag_order_watch_start(self, o):
        """Start the watch job (looks only, works also while the agent is paused).

        Args:
            o (dict): job.

        Returns:
            str: Markdown reply.
        """
        o.update(state="watch", seen=False, t_watch=0.0, told=set())
        self._ag_order_say(o, "I watch your scan and touch nothing.")
        return ("**Watching.** I only look and report here; `job cancel` ends it."
                + ("" if getattr(self, "_ag_watch_on", False) else " **Needed:** tick *Scan watch*."))

    def _ag_order_watch(self, o):
        """Report on the operator's scan from the live analysis that runs anyway (no calls of its own).

        Args:
            o (dict): job.

        Returns:
            None.
        """
        st = self._ag_live_state()
        a = st.get("afm") or {}
        if not st.get("scanning"):
            if o["seen"]:
                o["seen"], o["state"] = False, "done"
                f = o.get("last") or []
                self._ag_order_say(o, "Your scan has ended. " + ("Seen: " + "; ".join(f) + "." if f else "Nothing unusual seen."))
            return
        if not o["seen"]:
            o.update(seen=True, t_watch=time.time())
            self._ag_order_say(o, "Your scan is running.")
        f = watch_findings(a) if a else []
        if (st.get("quality") or {}).get("clean") is False:
            f.append(f"STM lines are noisy ({st['quality'].get('line_noise_A')} A)")
        if f:
            o["last"] = f
        new = [x for x in f if x[:22] not in o["told"]]
        if new or time.time() - o["t_watch"] > WATCH_REPORT_S:
            o["told"].update(x[:22] for x in new)
            o["t_watch"] = time.time()
            rows = f"Row {st.get('rows')} of {st.get('ny')}" if st.get("rows") else "Running"
            dF = f", dF contrast {a['dF_contrast_Hz'][1] - a['dF_contrast_Hz'][0]:.2f} Hz" if a.get("dF_contrast_Hz") else ""
            self._ag_order_say(o, f"{rows}{dF}. " + ("; ".join(new) + "." if new else "Nothing new."))
