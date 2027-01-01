"""copilot_agent/model_router.py -- who answers a question: the local model, the external one, or the coded rule.

Order: local models (config "job_models.local", e.g. first the lab box, then this PC) -> external large model -> None (the
caller uses its coded default). A model is **insufficient** for a question when it cannot be reached, its answer
fails the caller's check, it says so itself ("need_help"), its confidence is low, or it changes its choice when the same
options are listed in reverse order. A question marked hard (local advice already failed) goes straight to the external model.

A local model may look up what it needs first (question key "lookup", spm_library.consult). The external model gets only the
prompt built by the caller (job.py: numbers and the operator's sentence; no goal or sample names, no file paths, no own notes),
general knowledge sections and, if "external.pictures" is on, one grey picture without labels. In confidential mode it
gets nothing. Every question is logged in logs/model_router.jsonl, everything sent outside also in
logs/external_calls.jsonl with copies of the pictures (spm_goals.external_log). No model reaches the instrument: callers accept only one of their own options."""
import json
import os
import re
import shutil
import tempfile
import time

from .constants import HERE

LOG = os.path.join(HERE, "logs", "model_router.jsonl")
DEFAULTS = {"local": [{"model": None, "host": None, "vram_mb": 9500}], "min_confidence": 0.6, "double_check": True,
            "external": {"auto": False, "pictures": True, "max_per_job": 12, "min_gap_s": 120, "timeout_s": 420}}


def config():
    """The "job_models" section of local_microscope_copilot_config.json over the defaults (read at every call).

    Returns:
        dict: local (list[dict]: model, host, vram_mb), min_confidence, double_check, confidential (bool), external (dict).
    """
    try:
        with open(os.path.join(HERE, "local_microscope_copilot_config.json")) as f:
            all_ = json.load(f)
        c = {**(all_.get("job_models") or {}), "confidential": bool(all_.get("confidential"))}
    except (OSError, ValueError):
        c = {"confidential": True}                          # unreadable: nothing goes outside
    return {**DEFAULTS, **c, "external": {**DEFAULTS["external"], **(c.get("external") or {})}}


def clean(text, words=()):
    """Remove file paths, mail addresses, IP numbers and given names from a text for the external model.

    Args:
        text (str): text.
        words (Iterable[str], optional): names to remove (goal, sample). Defaults to ().

    Returns:
        str: cleaned text.
    """
    text = re.sub(r"(?:~|\.{0,2})?/[\w.+\-]+(?:/[\w.+\-]*)+", "<file>", str(text))
    text = re.sub(r"\b[\w\-]+\.(?:nc|png|npz|vpdata|md|json)\b", "<file>", text)
    text = re.sub(r"[\w.+\-]+@[\w\-]+\.[\w.\-]+", "<mail>", text)
    text = re.sub(r"\b\d{1,3}(?:\.\d{1,3}){3}\b", "<ip>", text)
    for w in words:
        if w and len(str(w)) > 2:
            text = re.sub(re.escape(str(w)).replace("_", "[_ ]"), "<name>", text, flags=re.I)
    return text


def parse_json(text):
    """The first JSON object in a model answer.

    Args:
        text (str): answer, maybe with a code fence or words around it.

    Returns:
        dict: the object, or {} if there is none.
    """
    i = (text or "").find("{")
    while i >= 0:
        try:
            o, _ = json.JSONDecoder().raw_decode(text[i:])
            return o if isinstance(o, dict) else {}
        except ValueError:
            i = text.find("{", i + 1)
    return {}


def ask_local(entry, prompt, images=()):
    """One call to an Ollama server.

    Args:
        entry (dict): model, host (None = the configured defaults).
        prompt (str): prompt.
        images (Iterable[str], optional): picture paths. Defaults to ().

    Returns:
        dict: the model's JSON answer.
    """
    import spm_goals as G
    return G._ollama(prompt, images=images, model=entry.get("model"), host=entry.get("host"),
                     timeout=float(entry.get("timeout_s") or 300))


def ask_external(prompt, images=(), timeout=420, what="job"):
    """One call to the external large model, from an empty folder (no project files, memory, tools or settings).

    Args:
        prompt (str): cleaned prompt.
        images (Iterable[str], optional): pictures; copied under neutral names. Defaults to ().
        timeout (float, optional): s. Defaults to 420.
        what (str, optional): purpose, for the log of everything sent outside. Defaults to "job".

    Returns:
        dict: the model's JSON answer ({} if it sent none).

    Raises:
        RuntimeError: not configured, or the call failed.
    """
    import spm_goals as G
    lm, _, why = G.large_model_status()
    if not lm:
        raise RuntimeError(why)
    d = tempfile.mkdtemp(prefix="olli_ask_")
    try:
        pics = []
        for n, p in enumerate(p for p in images if p and os.path.exists(p)):
            pics.append(shutil.copy(p, os.path.join(d, f"picture{n + 1}{os.path.splitext(p)[1]}")))
        if lm.get("backend") == "claude-code":
            txt, _ = G._claude_code_llm(lm, prompt, pics, timeout=timeout, isolated=d, what=what)
        else:
            txt, _ = G._large_llm(prompt, pics, what=what)
        return parse_json(txt)
    finally:
        shutil.rmtree(d, ignore_errors=True)


class ModelRouter:
    """Asks the models in order and decides whether an answer is good enough."""

    def __init__(self, resources=None, cfg=config, local=ask_local, external=ask_external, log=LOG):
        """Create the router.

        Args:
            resources (Callable[[float], str] | None, optional): need in MB -> "" or why a model on this PC must not
                be loaded now (the live gxsm4 has priority). Defaults to None (never load here).
            cfg, local, external (Callable, optional): replaced in the tests.
            log (str | None, optional): log file. Defaults to LOG.
        """
        self.resources, self.cfg, self.local, self.external, self.log = resources, cfg, local, external, log
        self.n_ext, self.t_ext = {}, 0.0

    def _problem(self, out, q, c):
        """Why an answer is not good enough.

        Args:
            out (dict): answer.
            q (dict): question (see ask()).
            c (dict): config.

        Returns:
            str: "" if it is good enough.
        """
        if not isinstance(out, dict) or not out or "raw" in out:
            return "no JSON answer"
        p = q["check"](out)
        if p:
            return p
        if out.get("need_help"):
            return "says it is not sure enough"
        try:
            conf = float(out.get("confidence"))
        except (TypeError, ValueError):
            return "gives no confidence"
        return f"confidence {conf:.2f}" if not c["min_confidence"] <= conf <= 1.0 else ""

    def ask(self, q):
        """Answer one question (blocking; run it in a thread).

        Args:
            q (dict): "job" (str, id for the call limit), "kind" (str), "prompt" (Callable[[bool], str]: reversed
                option order? -> prompt), "check" (Callable[[dict], str]: "" or what is wrong), "key" (str: the
                answer field that must not change with the order), optional "images", "hard" (bool), "names" (words to
                remove for the external model), "lookup" (Callable[[ask], str]: knowledge chosen by the local model),
                "know" (str: knowledge for the external model), "local_only" (bool).

        Returns:
            dict: {"answer" (dict | None), "by" (str), "trail" (list[str]: why the earlier models were not enough),
            "sent" (int | None: pictures sent outside; None = nothing was sent)}.
        """
        c, trail, sent = self.cfg(), [], None
        for e in [] if q.get("hard") else c["local"]:
            name = f"local {e.get('model') or 'default'}"
            host = e.get("host") or ""
            if not host or "127.0.0.1" in host or "localhost" in host:
                why = self.resources(float(e.get("vram_mb") or 9500)) if self.resources else "not allowed on this PC"
                if why:
                    trail.append(f"{name}: {why}")
                    continue
            try:
                know = q["lookup"](lambda p: self.local(e, p)) + "\n\n" if q.get("lookup") else ""
                out = self.local(e, know + q["prompt"](False), q.get("images") or ())
                p = self._problem(out, q, c)
                if not p and c["double_check"] and q.get("key"):
                    o2 = self.local(e, know + q["prompt"](True), q.get("images") or ())
                    if self._problem(o2, q, c) or o2.get(q["key"]) != out.get(q["key"]):
                        p = "second answer differs"
            except Exception as x:
                p, out = f"not reachable ({str(x)[:80]})", None
            if not p:
                return self._done(q, out, name, trail)
            trail.append(f"{name}: {p}")
        x, job = c["external"], q.get("job")
        if q.get("local_only"):
            pass
        elif c.get("confidential"):
            trail.append("external model: confidential mode is on")
        elif not x.get("auto"):
            trail.append("external model: automatic use is off")
        elif self.n_ext.get(job, 0) >= x["max_per_job"]:
            trail.append(f"external model: limit of {x['max_per_job']} calls for this job reached")
        elif time.time() - self.t_ext < x["min_gap_s"]:
            trail.append("external model: last call too recent")
        else:
            self.n_ext[job], self.t_ext = self.n_ext.get(job, 0) + 1, time.time()
            pics = [p for p in q.get("images") or () if p and os.path.exists(p)] if x.get("pictures") else []
            sent = len(pics)
            try:
                out = self.external(clean((q["know"] + "\n\n" if q.get("know") else "") + q["prompt"](False), q.get("names") or ()),
                                    pics, x["timeout_s"], f"job {job}: {q.get('kind')}")
                p = self._problem(out, q, c)
            except Exception as e_:
                p = str(e_)[:120]
            if not p:
                return self._done(q, out, "external model", trail, sent)
            trail.append(f"external model: {p}")
        return self._done(q, None, "coded rule", trail, sent)

    def _done(self, q, out, by, trail, sent=None):
        """Log and return the result of ask().

        Args:
            q (dict): question.
            out (dict | None): accepted answer.
            by (str): who answered.
            trail (list[str]): reasons.
            sent (int | None, optional): pictures sent outside. Defaults to None (nothing was sent).

        Returns:
            dict: see ask().
        """
        r = {"answer": out, "by": by, "trail": trail, "sent": sent}
        if self.log:
            try:
                os.makedirs(os.path.dirname(self.log), exist_ok=True)
                with open(self.log, "a") as f:
                    f.write(json.dumps({"t": time.strftime("%Y-%m-%d %H:%M:%S"), "job": q.get("job"),
                                        "kind": q.get("kind"), "hard": bool(q.get("hard")),
                                        "prompt": q["prompt"](False), **r}, default=str) + "\n")
            except OSError:
                pass
        return r
