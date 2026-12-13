#!/usr/bin/env python3
"""Shadow advisor: an occasional, background LLM second opinion on MAJOR next-step decisions (operator, 2026-12-11).

- No authority: it never executes or changes anything. The deterministic choice runs; the advice is logged next to
  it (logs/advisor.jsonl + goal ledger), shown in the scan-watch panel, and disagreements go to the goal discussion.
- Occasional: one decision slot (a newer decision replaces a waiting one), at most one model call per
  MIN_INTERVAL_S, run in a background thread while the scan watch goes on.
- Resource guards (the live gxsm4 has priority): GPU only, and only if VRAM in use + model fits and the host has at
  least MIN_MEM_AVAIL_GB available; otherwise the decision is skipped (logged). keep_alive 0 (model unloaded).
- Decision kinds:
    co_check   after a CO pickup / apex-reconfigure / AFM-test scan: is the tip CO-terminated? (image attached) and
               what next (continue pickup, afm_test, tip_tune, lower bias, new area, ask operator)
    next_step  after a scan, when the goal playbook chooses its next move: agree, or which offered move instead
- Labels: the operator's 'co on' / 'co off' / 'co reset' and 'advisor good' / 'advisor bad' (Steer) are recorded
  against the last advice, so its value can be measured before it is ever allowed to decide anything.
"""
import json
import os
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
LOG = os.path.join(HERE, "logs", "advisor.jsonl")
IMG_DIR = os.path.join(HERE, "logs", "advisor_img")
MIN_INTERVAL_S = 600.0        # at most one model call per 10 min ("occasional")
MIN_MEM_AVAIL_GB = 4.0        # host RAM that must stay available (gxsm4 was killed under memory pressure before)
CALL_TIMEOUT_S = 300
CO_PLANS = ("co_pick", "co_reconfigure", "co_afm_test")

CO_SCHEMA = {
    "co_tip": "yes | no | unsure -- is the tip CO-terminated, judged from this scan",
    "confidence": "0..1",
    "evidence": "what in the image supports it (halo rings around the CO spots, sharpness, bond contrast in AFM) "
                "or speaks against it -- only what you actually see",
    "next": "one of: continue_pickup | afm_test | tip_tune | lower_bias | new_area | ask_operator",
    "why": "one or two sentences",
    "agree_with_deterministic": "true | false",
}


def _mem_avail_gb():
    try:
        for ln in open("/proc/meminfo"):
            if ln.startswith("MemAvailable:"):
                return int(ln.split()[1]) / 1048576.0
    except Exception:
        pass
    return None


def _log(rec):
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    rec = dict(rec, t=time.strftime("%Y-%m-%d %H:%M:%S"))
    with open(LOG, "a") as f:
        f.write(json.dumps(rec, default=str) + "\n")
    return rec


def scan_png(folder, key_name=None, maxpix=600):
    """PNG of the newest (or the named) scan in folder: fresh rows only, dF for constant-height AFM, else topo"""
    import numpy as np
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import spm_observers as O
    import spm_session_review as R
    sc, _ = O.session_index(folder, since_t=time.time() - 6 * 3600)
    if key_name:
        sc = [s for s in sc if s["name"] == key_name] or sc
    if not sc:
        return None, None
    s = sc[-1]
    scan = R.load_scan(s["key"], s["chans"])
    img = R.fresh_image(scan, maxpix=maxpix)
    if img is None:
        return None, None
    img = img[0]
    a = np.asarray(img, float)
    if a.size == 0:
        return None, None
    lo, hi = np.nanpercentile(a, [1, 99])
    os.makedirs(IMG_DIR, exist_ok=True)
    p = os.path.join(IMG_DIR, f"{time.strftime('%Y%m%d-%H%M%S')}_{s['name'][-12:]}.png")
    plt.imsave(p, np.clip(a, lo, hi), cmap="gray")
    info = {"scan": s["name"], "mode": scan.get("mode", "STM topo"), "range_A": scan.get("rangex"),
            "bias_mV": round((scan.get("bias_V") or 0) * 1000, 1),
            "current_pA": round((scan.get("setpoint_nA") or 0) * 1000, 1),
            "dF_median_Hz": (scan.get("quality") or {}).get("dF_median_Hz")}
    return p, info


class ShadowAdvisor:
    def __init__(self, vram_fn=None, vram_need_mb=9500, vram_limit_mb=15000):
        self.enabled = True
        self.vram_fn, self.vram_need_mb, self.vram_limit_mb = vram_fn, vram_need_mb, vram_limit_mb
        self._lock = threading.Lock()
        self._pending = None
        self._thread = None
        self._last_call_t = 0.0
        self.state = "idle"
        self.last = None              # last advice record (shown in the watch panel)

    # ---- intake (called from the GUI thread; never blocks) ----
    def submit(self, kind, goal, folder, det, prev_plan=None):
        if not self.enabled or not goal or goal == "(none)":
            return
        scan = None
        if kind == "co_check":                 # pin the scan now: the next scan may have started when the call runs
            try:
                import spm_observers as O
                sc, _ = O.session_index(folder, since_t=time.time() - 6 * 3600)
                scan = sc[-1]["name"] if sc else None
            except Exception:
                pass
        with self._lock:
            if (self._pending or {}).get("kind") == "co_check" and kind != "co_check":
                return                         # a waiting CO check is worth more than a routine next-step opinion
            self._pending = {"kind": kind, "goal": goal, "folder": folder, "det": det, "prev_plan": prev_plan,
                             "scan": scan, "t_submit": time.time()}
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._run, name="shadow_advisor", daemon=True)
                self._thread.start()

    def label(self, goal, label, note=""):
        """operator outcome for the last advice ('co_on', 'co_off', 'co_reset', 'good', 'bad')"""
        ref = (self.last or {}).get("id")
        rec = _log({"kind": "label", "goal": goal, "label": label, "ref": ref, "note": note})
        if self.last and self.last.get("kind") == "co_check" and label in ("co_on", "co_off"):
            said = (self.last.get("advice") or {}).get("co_tip")
            rec["hit"] = (said == "yes") == (label == "co_on") if said in ("yes", "no") else None
            _log({"kind": "label_eval", "ref": ref, "advisor_said": said, "operator": label, "hit": rec["hit"]})
        return rec

    # ---- worker ----
    def _run(self):
        while True:
            with self._lock:
                job = self._pending
                if job is None:
                    self.state = "idle"
                    return
            wait = self._last_call_t + MIN_INTERVAL_S - time.time()
            if wait > 0:
                self.state = f"waiting {wait / 60:.0f} min (rate limit) for: {job['kind']}"
                time.sleep(min(wait, 30.0))
                continue
            with self._lock:
                job, self._pending = self._pending, None
            if not self.enabled:
                continue
            why = self._resources_ok()
            if why:
                self.last = _log({"kind": job["kind"], "goal": job["goal"], "skipped": why})
                continue
            self.state = f"thinking: {job['kind']}"
            self._last_call_t = time.time()
            try:
                rec = self._co_check(job) if job["kind"] == "co_check" else self._next_step(job)
            except Exception as e:
                rec = {"kind": job["kind"], "goal": job["goal"], "error": str(e)[:200]}
            rec["id"] = f"{time.strftime('%Y%m%d-%H%M%S')}-{job['kind']}"
            self.last = _log(rec)
            self._publish(rec)

    def _resources_ok(self):
        m = _mem_avail_gb()
        if m is not None and m < MIN_MEM_AVAIL_GB:
            return f"host RAM available {m:.1f} GB < {MIN_MEM_AVAIL_GB} GB"
        v = self.vram_fn() if self.vram_fn else None
        if v is None or v + self.vram_need_mb > self.vram_limit_mb:
            return f"VRAM in use {v} MB + model {self.vram_need_mb} MB > {self.vram_limit_mb} MB"
        return ""

    # ---- decisions ----
    def _co_check(self, job):
        import spm_goals as G
        goal, folder, det = job["goal"], job["folder"], job["det"]
        png, info = scan_png(folder, job.get("scan"))
        if not png:
            return {"kind": "co_check", "goal": goal, "error": "no scan image"}
        meta = G.load_goal(goal)[0]
        try:
            tip = G.load_state(goal).get("tip") or {}
        except Exception:
            tip = {}
        prompt = "\n".join([
            "You are a SHADOW advisor of an SPM (LT-STM / qPlus-AFM) agent. Your answer is logged next to the "
            "deterministic decision and does NOT execute; the operator compares both later. Be honest about "
            "uncertainty -- 'unsure' is a good answer when the image does not show it.",
            "", "## Knowledge (key points)",
            G.knowledge_text("compact", samples=meta.get("knowledge"), max_chars=7000, substrate=meta.get("substrate")),
            "", "## The attached image", json.dumps(info),
            "It is the scan that just finished (grey scale, fresh rows only; dF if constant-height AFM, else STM Z).",
            f"Previous plan: {job.get('prev_plan')}",
            "", "## Tip state (deterministic measurements)", json.dumps({k: tip.get(k) for k in
                ("base_dF_flat_Hz", "at_ref_gap", "unstable", "jump_Hz", "name")}),
            "", "## Deterministic decision (what will run)", json.dumps(det, default=str)[:1500],
            "", "## Answer", "One JSON object with exactly these keys:", json.dumps(CO_SCHEMA, indent=1)])
        out = G._ollama(prompt, images=[png], cpu_only=False, timeout=CALL_TIMEOUT_S)
        return {"kind": "co_check", "goal": goal, "scan": info.get("scan"), "image": png, "det": det,
                "advice": {k: out.get(k) for k in CO_SCHEMA}, "backend": out.get("_backend"),
                "latency_s": out.get("_latency_s"), "raw": out.get("raw")}

    def _next_step(self, job):
        import spm_goals as G
        goal, det = job["goal"], job["det"]
        A = G.assess(goal)
        try:
            tip = G.load_state(goal).get("tip")
        except Exception:
            tip = None
        opts = G.options(goal, A, tip)
        extra = ("## You are a SHADOW advisor\nThe deterministic playbook has ALREADY chosen the move below; it runs "
                 "regardless. Give your own choice from the offered moves, and add two keys to your JSON: "
                 "'agree_with_deterministic' (true/false) and 'confidence' (0..1).\nDeterministic choice: "
                 + json.dumps(det, default=str)[:1200])
        out = G._ollama(G.build_prompt(goal, A, opts, tip, extra=extra), cpu_only=False, timeout=CALL_TIMEOUT_S)
        ok, why = G.validate_choice(out, opts)
        return {"kind": "next_step", "goal": goal, "det": det, "valid": ok, "invalid_why": why,
                "advice": {"choice": out.get("choice"), "agree_with_deterministic": out.get("agree_with_deterministic"),
                           "confidence": out.get("confidence"), "assessment": out.get("assessment"),
                           "question_for_operator": out.get("question_for_operator")},
                "backend": out.get("_backend"), "latency_s": out.get("_latency_s"), "raw": out.get("raw")}

    def _publish(self, rec):
        import spm_goals as G
        g = rec.get("goal")
        if not g or rec.get("error"):
            return
        try:
            G.ledger_add(g, {"kind": "advisor", "id": rec["id"], "decision": rec["kind"], "advice": rec.get("advice"),
                             "det": rec.get("det"), "backend": rec.get("backend")})
            a = rec.get("advice") or {}
            if str(a.get("agree_with_deterministic")).lower() in ("false", "0", "no"):
                G.discussion_add(g, f"shadow advisor ({rec.get('backend')})",
                                 f"I disagree with the deterministic decision ({rec['kind']}): "
                                 + json.dumps(a, default=str)[:900])
        except Exception:
            pass

    # ---- display ----
    def summary_md(self):
        if not self.enabled:
            return "**LLM advisor:** off"
        s = f"**LLM advisor (shadow, no authority):** {self.state}"
        r = self.last
        if not r:
            return s
        if r.get("skipped"):
            return s + f" -- last {r['kind']} skipped at {r['t'][11:16]}: {r['skipped']}"
        if r.get("error"):
            return s + f" -- last {r['kind']} failed at {r['t'][11:16]}: {r['error'][:120]}"
        a = r.get("advice") or {}
        if r["kind"] == "co_check":
            body = (f"CO tip **{a.get('co_tip')}** (conf {a.get('confidence')}) on scan {r.get('scan', '')[-3:]}; next: "
                    f"**{a.get('next')}** -- {str(a.get('why'))[:220]}")
        else:
            ch = a.get("choice") or {}
            body = (f"next step **{ch.get('action')}** {ch.get('candidate') or ''} (conf {a.get('confidence')}) -- "
                    f"{str(ch.get('why'))[:220]}" + ("" if r.get("valid", True) else f" [invalid: {r.get('invalid_why')}]"))
        agree = str(a.get("agree_with_deterministic")).lower()
        tag = " -- **disagrees** with the rules" if agree in ("false", "0", "no") else (
            " -- agrees" if agree in ("true", "1", "yes") else "")
        return s + f"\n\n{r['t'][11:16]} {body}{tag}. _Steer: 'advisor good' / 'advisor bad' rates it._"
