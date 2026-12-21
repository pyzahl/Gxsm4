"""recognition/adapters.py -- thin wrappers that give a detector the registry's call contract.

A detector whose own signature does not fit its task contract (model files, sys.path set-up, a remote model host)
is wrapped here; plain detectors (spm_observers.*) are referenced directly from tasks.json.
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AFM_QUALITY_DIR = os.path.join(ROOT, "afm_quality")


def afm_image_quality(dF, px_A, exclude=None, model_path=None, stride=8):
    """Far / close / good judgement of a constant-height dF image (afm_quality patch classifier, pico-pilot labels).

    Args:
        dF (np.ndarray, shape (ny, nx), float): frequency-shift image in Hz (fresh rows only).
        px_A (float): pixel size in A.
        exclude (np.ndarray | None, shape (ny, nx), bool, optional): pixels not to judge (e.g. where the current
            limiter lifted Z). Defaults to None.
        model_path (str | None, optional): classifier weights; None = afm_quality.MODEL. Defaults to None.
        stride (int, optional): patch stride in px. Defaults to 8.

    Returns:
        dict: {"verdict": "far"|"close"|"good"|"limited"|"none", "molecule": {"far": float, "close": float,
            "good": float} (shares over the molecule area), "fractions": dict[str, float], "cls_map": np.ndarray,
            "img": np.ndarray, "scale": float}, or {"error": str} (no model, image smaller than a patch, ...).
    """
    if AFM_QUALITY_DIR not in sys.path:
        sys.path.insert(0, AFM_QUALITY_DIR)
    import afm_quality as AQ
    mp = model_path or AQ.MODEL
    if not os.path.exists(mp):
        return {"error": "no model (afm_quality/model/afm_patch_cls.pt): run 'afm_quality.py train'"}
    return AQ.judge(dF, px_A, mp, stride=stride, exclude=exclude)


def vision_json(prompt, images=(), model=None, host=None, timeout=900, cpu_only=False):
    """Ask a vision-language model (ollama /api/chat) for one JSON object about the attached image(s).

    Args:
        prompt (str): full prompt incl. the requested JSON schema.
        images (Sequence[str], optional): PNG/JPEG file paths to attach. Defaults to ().
        model (str | None, optional): model name; None = "agent_model" of local_microscope_copilot_config.json.
            Defaults to None.
        host (str | None, optional): ollama base URL, e.g. "http://ai-box:11434"; None = "ollama_host" of the
            config (local GPU). Defaults to None.
        timeout (float, optional): request timeout in s. Defaults to 900.
        cpu_only (bool, optional): force CPU inference (num_gpu 0). Defaults to False.

    Returns:
        dict: the model's JSON answer plus "_backend" (str), "_latency_s" (float) and "raw" (str) as returned by
            spm_goals._ollama.
    """
    import spm_goals as G
    return G._ollama(prompt, images=images, model=model, cpu_only=cpu_only, timeout=timeout, host=host)


def is_remote(task_params):
    """Whether a task's model runs on another host (then the local VRAM guard does not apply).

    Args:
        task_params (dict): the task's params from the registry.

    Returns:
        bool: True if params["host"] names a host other than localhost / 127.0.0.1.
    """
    h = (task_params or {}).get("host") or ""
    return bool(h) and not any(x in h for x in ("://127.0.0.1", "://localhost", "://[::1]"))
