"""recognition -- registry of the copilot's image / feature recognition tasks, looked up by task name.

Every recognition step of the agent (tip state from a scan, feature map, sharpness trend, AFM image quality, CO-tip
vision check, ...) is called through this registry instead of importing a detector directly:

    import recognition as REC
    ts = REC.run("tip_state", key, chans)

The task -> implementation table is recognition/tasks.json (versioned defaults). An optional
recognition/tasks.local.json (not versioned) overrides single fields per task, e.g. to try another detector or a
larger vision model on a remote GPU box:

    {"co_tip_vision": {"params": {"model": "qwen3-vl:32b", "host": "http://ai-box:11434"}}}

Swapping a detector: write a function with the same inputs/outputs as the task's "contract" in tasks.json, point
"impl" at it ("package.module:function"). Both JSON files are re-read when they change (no GUI restart); the
implementation module is imported once (restart to reload changed detector code). If "impl" cannot be imported and
the task has a "fallback", the fallback is used and a warning is printed once.
"""
import functools
import importlib
import json
import os
import sys
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
TASKS_JSON = os.path.join(HERE, "tasks.json")
LOCAL_JSON = os.path.join(HERE, "tasks.local.json")
ROOT = os.path.dirname(HERE)                       # project folder: detector modules are imported from here

_lock = threading.Lock()
_cache = {"stamp": None, "tasks": {}, "fns": {}}
_warned = set()


def _stamp():
    """Modification state of the two task tables.

    Returns:
        tuple[float | None, float | None]: mtimes of tasks.json and tasks.local.json (None = file missing).
    """
    return tuple(os.path.getmtime(p) if os.path.exists(p) else None for p in (TASKS_JSON, LOCAL_JSON))


def _merge(base, over):
    """Merge one task override into its default entry ("params" merged key by key, other fields replaced).

    Args:
        base (dict): default task entry from tasks.json (may be empty for a task defined only locally).
        over (dict): override entry from tasks.local.json.

    Returns:
        dict: the merged task entry.
    """
    out = dict(base)
    for k, v in over.items():
        out[k] = {**base.get("params", {}), **v} if k == "params" and isinstance(v, dict) else v
    return out


def tasks():
    """The task table (defaults merged with the local overrides), re-read when either JSON file changed.

    Returns:
        dict[str, dict]: task name -> entry {"impl": "module:function", "params": dict, "fallback": str (optional),
            "doc": str, "contract": {"inputs": str, "returns": str}, "tags": list[str]}. Keys starting with "_" are
            comments and are not returned.

    Raises:
        json.JSONDecodeError: tasks.json is not valid JSON (a broken tasks.local.json is ignored with a warning).
    """
    st = _stamp()
    with _lock:
        if st != _cache["stamp"]:
            T = {k: v for k, v in json.load(open(TASKS_JSON)).items() if not k.startswith("_")}
            if os.path.exists(LOCAL_JSON):
                try:
                    for k, v in json.load(open(LOCAL_JSON)).items():
                        if not k.startswith("_"):
                            T[k] = _merge(T.get(k, {}), v)
                except Exception as e:
                    print(f"[recognition] ignoring {LOCAL_JSON}: {e}", file=sys.stderr)
            _cache.update(stamp=st, tasks=T, fns={})
        return _cache["tasks"]


def _resolve(spec):
    """Import an implementation given as "package.module:function" (or "module:Class.attr").

    Args:
        spec (str): implementation reference; modules are imported relative to the project folder.

    Returns:
        Callable: the referenced function.

    Raises:
        ImportError | AttributeError | ValueError: the module or attribute does not exist / spec is malformed.
    """
    mod, _, attr = spec.partition(":")
    if not attr:
        raise ValueError(f"impl '{spec}' must be 'module:function'")
    if ROOT not in sys.path:
        sys.path.insert(0, ROOT)
    obj = importlib.import_module(mod)
    for a in attr.split("."):
        obj = getattr(obj, a)
    return obj


def get(task):
    """The callable for a task, with the task's JSON "params" bound as keyword defaults (caller keywords win).

    Args:
        task (str): task name, a key of tasks.json / tasks.local.json.

    Returns:
        Callable[..., Any]: the implementation (or its fallback), wrapped so params apply as defaults.

    Raises:
        KeyError: unknown task.
        ImportError: neither the implementation nor a fallback can be imported.
    """
    T = tasks()
    if task not in T:
        raise KeyError(f"unknown recognition task '{task}' (known: {sorted(T)})")
    fns = _cache["fns"]
    if task in fns:
        return fns[task]
    e = T[task]
    try:
        fn = _resolve(e["impl"])
    except Exception as err:
        if not e.get("fallback"):
            raise ImportError(f"recognition task '{task}': cannot load {e['impl']}: {err}") from err
        if task not in _warned:
            _warned.add(task)
            print(f"[recognition] {task}: {e['impl']} unavailable ({err}); using fallback {e['fallback']}",
                  file=sys.stderr)
        fn = _resolve(e["fallback"])
    params = dict(e.get("params") or {})

    @functools.wraps(fn)
    def call(*args, **kw):
        """The implementation with the task's JSON params as keyword defaults.

        Args:
            *args: positional inputs of the task contract.
            **kw: keyword inputs; override the JSON params.

        Returns:
            Any: the implementation's result.
        """
        return fn(*args, **{**params, **kw})
    call.task, call.impl, call.params = task, e["impl"], params
    fns[task] = call
    return call


def run(task, *args, **kw):
    """Run a recognition task.

    Args:
        task (str): task name (see tasks.json).
        *args: positional inputs as described in the task's "contract".
        **kw: keyword inputs; override the task's JSON params.

    Returns:
        Any: whatever the task's contract says (mostly a dict of measurements).

    Raises:
        KeyError | ImportError: see get(); exceptions of the implementation pass through unchanged.
    """
    return get(task)(*args, **kw)


def by_tag(tag):
    """Task names carrying a tag (e.g. "goal_observer": usable as `observer:` in a goal.md).

    Args:
        tag (str): tag to filter on.

    Returns:
        list[str]: sorted task names.
    """
    return sorted(k for k, v in tasks().items() if tag in (v.get("tags") or []))


def describe(task=None):
    """Human/LLM-readable summary of one or all tasks (name, implementation, params, contract).

    Args:
        task (str | None, optional): one task name; None lists all. Defaults to None.

    Returns:
        str: markdown text.
    """
    T = tasks()
    L = []
    for k in ([task] if task else sorted(T)):
        e = T[k]
        c = e.get("contract") or {}
        L += [f"### {k}", e.get("doc", ""), f"- impl: `{e.get('impl')}`" +
              (f" (fallback `{e['fallback']}`)" if e.get("fallback") else ""),
              f"- params: `{json.dumps(e.get('params') or {})}`",
              f"- inputs: {c.get('inputs', '?')}", f"- returns: {c.get('returns', '?')}", ""]
    return "\n".join(L)


class TaggedTasks:
    """Read-only mapping view of the tasks with one tag: name -> callable, always current (follows JSON edits).

    Used for spm_goals.OBSERVERS (goal.md `observer: <task>`).

    Args:
        tag (str): the tag that selects the tasks.
    """

    def __init__(self, tag):
        """Remember the tag.

        Args:
            tag (str): the tag that selects the tasks.

        Returns:
            None.
        """
        self.tag = tag

    def get(self, name, default=None):
        """Callable of a tagged task.

        Args:
            name (str): task name.
            default (Any, optional): returned when the name is not a task with this tag. Defaults to None.

        Returns:
            Callable | Any: get(name) or default.
        """
        return get(name) if name in by_tag(self.tag) else default

    def __contains__(self, name):
        """Membership test.

        Args:
            name (str): task name.

        Returns:
            bool: True if name is a task with this tag.
        """
        return name in by_tag(self.tag)

    def __iter__(self):
        """Iterate over the tagged task names.

        Returns:
            Iterator[str]: task names.
        """
        return iter(by_tag(self.tag))

    def __getitem__(self, name):
        """Callable of a tagged task.

        Args:
            name (str): task name.

        Returns:
            Callable: the task.

        Raises:
            KeyError: not a task with this tag.
        """
        if name not in self:
            raise KeyError(name)
        return get(name)
