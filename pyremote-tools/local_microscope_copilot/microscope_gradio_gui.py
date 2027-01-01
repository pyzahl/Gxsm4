#!/usr/bin/python3
"""
Gradio GUI skeleton for the local GXSM4 microscope copilot.

The GUI keeps Ollama chat advisory by default. A small set of deterministic
Level-1 chat commands may be routed through the same explicit safety gates as
the button controls when the operator arms chat actions.
"""

import argparse
import ast
import html
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
import time
import traceback

os.environ.setdefault("MPLCONFIGDIR", "/tmp/matplotlib-gxsm4-copilot")
# readers must never hold HDF5 file locks: gxsm4 re-writes these .nc files while a scan runs (lock -> EACCES in gxsm)
os.environ.setdefault("HDF5_USE_FILE_LOCKING", "FALSE")

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import requests

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent
DEFAULT_SSL_CERTFILE = "/etc/grafana/ltncafm_cfn_bnl_gov.pem"
DEFAULT_SSL_KEYFILE = "/etc/grafana/ltncafm_cfn_bnl_gov_privkey.key"
DEFAULT_CONTROLLER_CONFIG = SCRIPT_DIR / "microscope_controller_config.json"
DEFAULT_GUI_CONFIG = SCRIPT_DIR / "microscope_gui_config.json"
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(1, str(PROJECT_ROOT))

from microscope_actions import (
    LandscapeNavigationController,
    Level3ProtectedController,
    MicroscopeActionRunner,
    TipImprovementActivityController,
)
from microscope_coordinates import InstrumentGains, ScanGeometry
from microscope_gradio_auth import (
    DEFAULT_AUTH_PASSWORD_ENV,
    DEFAULT_AUTH_PASSWORD_FILE,
    DEFAULT_AUTH_USER,
    resolve_gradio_auth,
)
from microscope_gradio_gvp import GvpGuiMixin
from microscope_gradio_policy import (
    ACTION_CLAIM_RE,
    CHAT_ROUTER_HELP,
    CONTROL_LEVEL_HELP,
    CONTROL_LEVELS,
    DEFAULT_SYSTEM_PROMPT,
    HARDWARE_WORD_RE,
    KNOWN_READBACK_REFS,
    PARAM_ALIASES,
    PARAM_SPECS,
)
from microscope_gradio_scan import ScanGuiMixin
from microscope_gradio_tip_planner import TipPlannerGuiMixin
from microscope_gradio_approach import ApproachGuiMixin, build_approach_tab
from microscope_gradio_agent import AgentGuiMixin, AgentExecutorMixin, AgentLiveMixin, GoalGuiMixin, GuiLifecycleMixin, build_agent_tab, build_lifecycle_controls


EMERGENCY_STOP_CSS = """
#level3_emergency_stop {
    background: #b00020 !important;
    border: 3px solid #ffccd5 !important;
    color: #ffffff !important;
    font-size: 28px !important;
    font-weight: 900 !important;
    min-height: 76px !important;
    letter-spacing: 0 !important;
    box-shadow: 0 0 0 4px rgba(176, 0, 32, 0.18) !important;
}
#level3_emergency_stop:hover {
    background: #d40027 !important;
}
#gvp_emergency_stop {
    background: #b00020 !important;
    border: 3px solid #ffccd5 !important;
    color: #ffffff !important;
    font-size: 22px !important;
    font-weight: 900 !important;
    min-height: 58px !important;
    letter-spacing: 0 !important;
}
#gvp_emergency_stop:hover {
    background: #d40027 !important;
}
"""


def deep_merge_dict(base, override):
    """Recursively merge two dicts; values from ``override`` win.

    Nested dicts present in both inputs are merged recursively; any other value from ``override`` replaces the
    value in ``base``. Neither input is modified.

    Args:
        base (dict | None): base mapping (e.g. defaults). None is treated as {}.
        override (dict | None): mapping whose values take precedence. None is treated as {}.

    Returns:
        dict: new merged dict.
    """
    result = dict(base or {})
    for key, value in dict(override or {}).items():
        if (
            isinstance(value, dict)
            and isinstance(result.get(key), dict)
        ):
            result[key] = deep_merge_dict(result[key], value)
        else:
            result[key] = value
    return result


def load_json_file(path):
    """Load and return a JSON file.

    Args:
        path (str | Path): JSON file path.

    Returns:
        Any: decoded JSON content (normally a dict).

    Raises:
        OSError: if the file cannot be opened.
        json.JSONDecodeError: if the file is not valid JSON.
    """
    with open(path, "r") as file:
        return json.load(file)


def load_optional_json_file(path):
    """Load a JSON file if it exists, otherwise return an empty dict.

    Args:
        path (str | Path): JSON file path.

    Returns:
        Any: decoded JSON content, or {} if the file does not exist.
    """
    path = Path(path)
    if not path.exists():
        return {}
    return load_json_file(path)


def load_config(path, controller_config_path=None, gui_config_path=None):
    """Build the GUI configuration by layering controller, GUI and main config files.

    Merge order (later wins): controller config, GUI config, then the mandatory main config at ``path``.

    Args:
        path (str | Path): main (required) JSON config file.
        controller_config_path (str | Path | None, optional): controller config JSON. Defaults to None
            (DEFAULT_CONTROLLER_CONFIG, microscope_controller_config.json).
        gui_config_path (str | Path | None, optional): GUI config JSON. Defaults to None
            (DEFAULT_GUI_CONFIG, microscope_gui_config.json).

    Returns:
        dict: merged configuration.
    """
    controller_config_path = Path(controller_config_path or DEFAULT_CONTROLLER_CONFIG)
    gui_config_path = Path(gui_config_path or DEFAULT_GUI_CONFIG)
    config = {}
    config = deep_merge_dict(config, load_optional_json_file(controller_config_path))
    config = deep_merge_dict(config, load_optional_json_file(gui_config_path))
    config = deep_merge_dict(config, load_json_file(path))
    return config


class MicroscopeGradioBackend(ApproachGuiMixin, ScanGuiMixin, GvpGuiMixin, TipPlannerGuiMixin, AgentGuiMixin, AgentExecutorMixin, AgentLiveMixin, GoalGuiMixin, GuiLifecycleMixin):
    """Backend of the web GUI: state and callbacks of all tabs (see __init__ for the parameters).

    The tabs and the agent come from the mixins: gui_*.py for the tabs, copilot_agent/ for the agent.
    """

    def __init__(self, config, live=False, output_dir=None):
        """Create the GUI backend, its action controllers and, in live mode, connect to gxsm4.

        Defaults from the controller and GUI config files are deep-merged below ``config``. In live mode the
        initial PySHM connection is made under the microscope operation gate; a failure is stored in
        ``self.live_connection_error`` instead of raising.

        Args:
            config (dict): merged configuration (see load_config); keys such as "model", "ollama_host",
                "controller", "gui", "thv_base_url".
            live (bool, optional): True to drive the live gxsm4 instance, False for dry-run. Defaults to False.
            output_dir (str | Path | None, optional): directory for GUI outputs (plots, logs, JSON). Defaults to
                None (SCRIPT_DIR/gui_outputs). Created if missing.

        Returns:
            None.
        """
        defaults = {}
        defaults = deep_merge_dict(defaults, load_optional_json_file(DEFAULT_CONTROLLER_CONFIG))
        defaults = deep_merge_dict(defaults, load_optional_json_file(DEFAULT_GUI_CONFIG))
        self.config = deep_merge_dict(defaults, dict(config))
        self.live = bool(live)
        self.output_dir = Path(output_dir or SCRIPT_DIR / "gui_outputs")
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.runner = MicroscopeActionRunner(
            dry_run=not self.live,
            verbose=0,
        )
        self.nav = LandscapeNavigationController(
            self.runner,
            output_dir=str(self.output_dir),
        )
        self.activity = TipImprovementActivityController(
            self.runner,
            output_dir=str(self.output_dir),
        )
        self.level3 = Level3ProtectedController(
            self.runner,
            thv_base_url=self.controller_default(
                "level3_thv_base_url",
                self.config.get("thv_base_url", "http://192.168.40.10/"),
            ),
            output_dir=str(self.output_dir),
        )
        self.control_level = 0
        self.chat_context = {
            "last_parameter": None,
            "last_action_domain": None,
            "last_readback": {},
            "last_intent": None,
        }
        self.scan_view_state = {}
        self.live_xy_calibration = {
            "x_slope_A_per_V": None,
            "x_intercept_A": None,
            "y_slope_A_per_V": None,
            "y_intercept_A": None,
            "updated_at": None,
            "source": "not calibrated",
            "sample_count": {"x": 0, "y": 0},
        }
        self.live_xy_calibration_samples = {"x": [], "y": []}
        self.microscope_operation_lock = threading.Lock()
        self.microscope_operation_owner = None
        self.microscope_operation_depth = 0
        self.microscope_operation_stale_s = float(
            self.gui_default("operation_gate.stale_after_s", 180.0)
        )
        self.instrument_gains_cache = {
            "values": None,
            "updated_at": None,
            "error": None,
        }
        self.load_default_instrument_gains_cache()
        self.live_connection_error = None
        if self.live:
            operation_blocked = self.acquire_microscope_operation(
                "initial live GXSM connection",
                blocking=True,
            )
            try:
                if operation_blocked:
                    self.live_connection_error = operation_blocked
                else:
                    self.runner.connect()
            except Exception as exc:
                self.live_connection_error = {
                    "error": "{}: {}".format(type(exc).__name__, exc),
                    "traceback": traceback.format_exc(),
                }
            finally:
                if not operation_blocked:
                    self.release_microscope_operation()
        self.dconf_scan_range_cache = {
            "values": None,
            "updated_at": None,
            "error": None,
        }
        self.dconf_xyz_limit_cache = {
            "values": None,
            "updated_at": None,
            "error": None,
        }
        self.init_tip_planner_state()
        self.chat_messages = [{"role": "system", "content": DEFAULT_SYSTEM_PROMPT}]

    def nested_config(self, section, key, default=None):
        """Look up a dotted key inside one top-level config section.

        Args:
            section (str): top-level config section, e.g. "gui" or "controller".
            key (str): dotted path inside the section, e.g. "operation_gate.stale_after_s".
            default (Any, optional): value returned when any path component is missing. Defaults to None.

        Returns:
            Any: the configured value or ``default``.
        """
        value = self.config.get(section, {})
        for part in str(key).split("."):
            if not isinstance(value, dict) or part not in value:
                return default
            value = value[part]
        return value

    def gui_default(self, key, default=None):
        """Return a value from the "gui" config section.

        Args:
            key (str): dotted key inside the "gui" section.
            default (Any, optional): fallback value. Defaults to None.

        Returns:
            Any: configured value or ``default``.
        """
        return self.nested_config("gui", key, default)

    def controller_default(self, key, default=None):
        """Return a value from the "controller" config section.

        Args:
            key (str): dotted key inside the "controller" section.
            default (Any, optional): fallback value. Defaults to None.

        Returns:
            Any: configured value or ``default``.
        """
        return self.nested_config("controller", key, default)

    def controller_limits(self):
        """Return a copy of the controller safety limits.

        Returns:
            dict: "controller.safety_limits" config section (e.g. max bias/current/range limits), {} if absent.
        """
        return dict(self.controller_default("safety_limits", {}))

    def acquire_microscope_operation(self, name, blocking=False):
        """Acquire the re-entrant, per-thread microscope operation gate.

        Serializes GUI hardware operations (PySHM/get_slice, planner actions). The owning thread may re-enter
        (depth counter). An owner older than ``microscope_operation_stale_s`` held by another thread is
        cleared automatically.

        Args:
            name (str): human-readable operation name stored as the owner.
            blocking (bool, optional): if True, poll every 0.1 s until the gate is free; if False, return a
                "busy" dict immediately. Defaults to False.

        Returns:
            dict | None: None when the gate was acquired (or re-entered); otherwise a blocked dict with keys
            "blocked" (str, "microscope_operation_busy"), "requested_operation" (str), "current_operation"
            (dict: name, thread_id, started_at, started_monotonic), "current_operation_age_s" (float | None, s),
            "stale_after_s" (float, s) and "reason" (str).
        """
        thread_id = threading.get_ident()
        while True:
            with self.microscope_operation_lock:
                owner = self.microscope_operation_owner
                if (
                    owner
                    and owner.get("thread_id") != thread_id
                    and owner.get("started_monotonic") is not None
                    and time.monotonic() - float(owner.get("started_monotonic")) > self.microscope_operation_stale_s
                ):
                    self.microscope_operation_owner = None
                    self.microscope_operation_depth = 0
                    owner = None

                if owner and owner.get("thread_id") == thread_id:
                    self.microscope_operation_depth += 1
                    return None

                if not owner:
                    self.microscope_operation_owner = {
                        "name": str(name),
                        "thread_id": thread_id,
                        "started_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                        "started_monotonic": time.monotonic(),
                    }
                    self.microscope_operation_depth = 1
                    return None

                if not blocking:
                    age_s = None
                    if owner.get("started_monotonic") is not None:
                        age_s = time.monotonic() - float(owner.get("started_monotonic"))
                    return {
                        "blocked": "microscope_operation_busy",
                        "requested_operation": name,
                        "current_operation": owner,
                        "current_operation_age_s": age_s,
                        "stale_after_s": self.microscope_operation_stale_s,
                        "reason": (
                            "Another GUI hardware operation is active. Planner "
                            "and PySHM/get_slice actions are serialized to avoid "
                            "overlap. If this owner is stale it will be cleared "
                            "automatically after the stale timeout."
                        ),
                    }
            time.sleep(0.1)

    def release_microscope_operation(self):
        """Release one level of the microscope operation gate held by the calling thread.

        Does nothing if another thread owns the gate. The gate is freed when the depth reaches zero.

        Returns:
            None.
        """
        thread_id = threading.get_ident()
        with self.microscope_operation_lock:
            owner = self.microscope_operation_owner
            if not owner:
                self.microscope_operation_depth = 0
                return
            if owner.get("thread_id") != thread_id:
                return
            self.microscope_operation_depth = max(0, int(self.microscope_operation_depth) - 1)
            if self.microscope_operation_depth == 0:
                self.microscope_operation_owner = None

    def run_microscope_operation(self, name, callback, blocking=False):
        """Run a callback while holding the microscope operation gate.

        Args:
            name (str): operation name for the gate owner.
            callback (Callable[[], Any]): zero-argument function performing the hardware operation.
            blocking (bool, optional): wait for the gate instead of returning a busy result. Defaults to False.

        Returns:
            Any: callback result, or the JSON-safe blocked dict from acquire_microscope_operation when busy.
        """
        operation_blocked = self.acquire_microscope_operation(name, blocking=blocking)
        if operation_blocked:
            return self.jsonable(operation_blocked)
        try:
            return callback()
        finally:
            self.release_microscope_operation()

    def clamp_config_value(self, value, config_key, default_range):
        """Clamp a value to a [min, max] range taken from the controller config.

        Args:
            value (float): value to clamp.
            config_key (str): key in the "controller" config section holding a [min, max] pair.
            default_range (Sequence[float]): [min, max] used when the key is not configured.

        Returns:
            float: clamped value.
        """
        limits = self.controller_default(config_key, default_range)
        return max(float(limits[0]), min(float(limits[1]), value))

    def status_text(self):
        """Build the one-line GUI status string.

        Returns:
            str: "Mode: LIVE GXSM4|DRY RUN | Control: <level> | Ollama: <host> | Model: <model> | Output: <dir>".
        """
        mode = "LIVE GXSM4" if self.live else "DRY RUN"
        model = self.config.get("model", "qwen3:4b")
        host = self.config.get("ollama_host", "http://127.0.0.1:11434")
        return "Mode: {} | Control: {} | Ollama: {} | Model: {} | Output: {}".format(
            mode,
            CONTROL_LEVELS.get(self.control_level, self.control_level),
            host,
            model,
            self.output_dir,
        )

    def jsonable(self, value):
        """Convert a value to a JSON-serializable structure via the action runner.

        Args:
            value (Any): value possibly containing numpy arrays/scalars, Paths, etc.

        Returns:
            Any: JSON-serializable equivalent.
        """
        return self.runner._jsonable(value)

    def chat(self, message, history, chat_arm=False, llm_intent_mode=True):
        """Gradio chat handler: route a user message to deterministic commands, LLM intents or Ollama chat.

        Order: direct_safety_reply (deterministic routers), then optional LLM intent parsing, then a free
        advisory Ollama chat whose reply is passed through enforce_chat_action_boundary.

        Args:
            message (str): user chat text.
            history (list[dict] | None): Gradio "messages" history, items {"role": str, "content": str}.
            chat_arm (bool, optional): operator arm checkbox allowing Level-1 chat actions. Defaults to False.
            llm_intent_mode (bool, optional): try LLM JSON intent parsing before free chat. Defaults to True.

        Returns:
            tuple: (str: "" to clear the input box, list[dict]: updated chat history).
        """
        if not message:
            return "", history
        direct = self.direct_safety_reply(message, chat_arm=chat_arm)
        if direct is not None:
            history = list(history or [])
            history.append({"role": "user", "content": message})
            history.append({"role": "assistant", "content": direct})
            return "", history
        if llm_intent_mode:
            intent_reply = self.try_llm_intent_reply(message, chat_arm=chat_arm)
            if intent_reply is not None:
                history = list(history or [])
                history.append({"role": "user", "content": message})
                history.append({"role": "assistant", "content": intent_reply})
                return "", history
        level_note = "Current GUI control setting: {}. {}".format(
            CONTROL_LEVELS.get(self.control_level, self.control_level),
            "Live GUI mode is enabled." if self.live else "GUI is in dry-run mode.",
        )
        self.chat_messages.append(
            {"role": "user", "content": level_note + "\n\nUser: " + message}
        )
        try:
            reply = requests.post(
                self.config.get("ollama_host", "http://127.0.0.1:11434")
                + "/api/chat",
                json={
                    "model": self.config.get("model", "qwen3:4b"),
                    "messages": self.chat_messages,
                    "stream": False,
                    "options": {
                        "temperature": float(self.config.get("temperature", 0.2)),
                    },
                },
                timeout=180,
            )
            reply.raise_for_status()
            text = reply.json()["message"].get("content", "")
        except requests.ConnectionError:
            text = "Could not connect to Ollama. Start it with: `ollama serve`."
        except Exception as exc:
            text = "Chat error: {}".format(exc)
        text = self.enforce_chat_action_boundary(text)
        self.chat_messages.append({"role": "assistant", "content": text})
        history = list(history or [])
        history.append({"role": "user", "content": message})
        history.append({"role": "assistant", "content": text})
        return "", history

    def enforce_chat_action_boundary(self, text):
        """Prefix a safety correction if an LLM reply claims to have executed a hardware action.

        Args:
            text (str): LLM reply text.

        Returns:
            str: original text, or the text prefixed with a "SAFETY CORRECTION" note when it matches both
            ACTION_CLAIM_RE and HARDWARE_WORD_RE.
        """
        if ACTION_CLAIM_RE.search(text) and HARDWARE_WORD_RE.search(text):
            return (
                "SAFETY CORRECTION: No microscope hardware action was executed "
                "from this chat response. Chat is advisory only; use the GUI "
                "control-level selector, arm checkbox, and explicit action "
                "buttons to make live changes.\n\n"
                + text
        )
        return text

    def direct_safety_reply(self, message, chat_arm=False):
        """Try the deterministic chat routers in order and return the first reply.

        Order: route_chat_intent, try_chat_scan_analysis, try_chat_scan_action, try_chat_parameter_write (only
        for set/change/move-like verbs), try_chat_parameter_read.

        Args:
            message (str): user chat text.
            chat_arm (bool, optional): chat actions armed by the operator. Defaults to False.

        Returns:
            str | None: markdown reply, or None if no deterministic route matched.
        """
        text = str(message)
        routed = self.route_chat_intent(text, chat_arm=chat_arm)
        if routed is not None:
            return routed
        analysis_reply = self.try_chat_scan_analysis(text)
        if analysis_reply is not None:
            return analysis_reply
        action_reply = self.try_chat_scan_action(text, chat_arm=chat_arm)
        if action_reply is not None:
            return action_reply
        if re.search(
            r"\b(set|change|adjust|make|configure|apply|rotate|move|shift)\b",
            text,
            re.IGNORECASE,
        ):
            write_reply = self.try_chat_parameter_write(text, chat_arm=chat_arm)
            if write_reply is not None:
                return write_reply
        read_reply = self.try_chat_parameter_read(text)
        if read_reply is not None:
            return read_reply
        return None

    def try_llm_intent_reply(self, message, chat_arm=False):
        """Parse a microscope-like request with the LLM into a JSON intent and execute it safely.

        Args:
            message (str): user chat text.
            chat_arm (bool, optional): chat actions armed by the operator. Defaults to False.

        Returns:
            str | None: reply markdown; None if the message does not look like a microscope request.
        """
        if not self.looks_like_microscope_intent_request(str(message).lower()):
            return None
        try:
            intent = self.request_llm_intent(message)
        except requests.ConnectionError:
            return "Could not connect to Ollama for intent parsing. Start it with: `ollama serve`."
        except Exception as exc:
            return "LLM intent parsing failed safely: {}".format(exc)
        if intent is None:
            return (
                "I could not map that request to a known microscope intent. "
                "No hardware action was executed."
            )
        return self.execute_llm_intent(intent, original_message=message, chat_arm=chat_arm)

    def request_llm_intent(self, message):
        """Ask Ollama (JSON format, temperature 0) to map a chat request to an intent object.

        Args:
            message (str): user chat text.

        Returns:
            dict | None: intent dict with keys "intent" (str), "confidence" (float 0..1), "parameters" (dict),
            "rationale" (str); None if no JSON object could be parsed.

        Raises:
            requests.ConnectionError: if Ollama is not reachable.
            requests.HTTPError: on a non-2xx Ollama response.
        """
        prompt = self.build_llm_intent_prompt(message)
        reply = requests.post(
            self.config.get("ollama_host", "http://127.0.0.1:11434") + "/api/chat",
            json={
                "model": self.config.get("model", "qwen3:4b"),
                "messages": [
                    {
                        "role": "system",
                        "content": (
                            "You convert GXSM4 microscope chat requests into "
                            "strict JSON only. Do not explain. Do not claim "
                            "hardware actions. If unsure, use no_action."
                        ),
                    },
                    {"role": "user", "content": prompt},
                ],
                "stream": False,
                "format": "json",
                "options": {"temperature": 0.0},
            },
            timeout=60,
        )
        reply.raise_for_status()
        content = reply.json()["message"].get("content", "")
        obj = self.parse_llm_intent_json(content)
        if not isinstance(obj, dict):
            return None
        return obj

    def build_llm_intent_prompt(self, message):
        """Build the LLM prompt listing allowed intents, parameter shapes and unit rules.

        Args:
            message (str): user chat text (inserted JSON-quoted).

        Returns:
            str: prompt text.
        """
        template = """
Return exactly one JSON object with this shape:
{
  "intent": "one_allowed_intent",
  "confidence": 0.0,
  "parameters": {},
  "rationale": "short"
}

Allowed intents:
- set_parameter: parameters {"parameter": "bias|current_setpoint|scan_speed|rotation|offset_x|offset_y|feedback_cp|feedback_ci|slope_x|slope_y", "value": "number with required unit"}
- set_offsets_xy: parameters {"value": "number with length unit"}
- shift_image: parameters {"amount": "number with length unit", "direction": "left|right|up|down"}
- set_scan_geometry: parameters {"range": "number with length unit, optional", "points": integer optional, "rotation": "number deg optional"}
- start_scan: parameters {}
- restart_scan: parameters {}
- stop_scan: parameters {}
- read_parameter: parameters {"parameter": "bias|current_setpoint|scan_speed|rotation|offset_x|offset_y|feedback_cp|feedback_ci|slope_x|slope_y|scan_geometry|all"}
- analyze_scan: parameters {}
- load_tip_pulse: parameters {"pulse": "number V optional"}
- load_tip_dip: parameters {"contact_bias": "number V optional", "dip_depth": "number A optional", "ramp_time": "number s optional"}
- no_action: parameters {"reason": "why"}

Rules:
- Preserve user units exactly; do not convert 200 mV to 200 V.
- Physical values must include units. Unitless points/counts are allowed.
- Rotation may be unitless and then means degrees.
- For "set/apply bias", use set_parameter bias.
- For "offset X and Y to 0A", use set_offsets_xy.
- For "shift image/feature left/right/up/down", use shift_image.
- For "restart scan", use restart_scan.
- Use confidence below 0.75 if not clear.

User request: __USER_REQUEST__
""".strip()
        return template.replace("__USER_REQUEST__", json.dumps(str(message)))

    def parse_llm_intent_json(self, content):
        """Parse LLM output as JSON, falling back to the first balanced {...} object in the text.

        Args:
            content (str): raw LLM reply.

        Returns:
            Any | None: decoded JSON value, or None if nothing parseable was found.
        """
        text = str(content).strip()
        try:
            return json.loads(text)
        except Exception:
            pass
        start = text.find("{")
        if start < 0:
            return None
        depth = 0
        in_string = False
        escape = False
        for index, char in enumerate(text[start:], start=start):
            if escape:
                escape = False
                continue
            if char == "\\":
                escape = True
                continue
            if char == '"':
                in_string = not in_string
                continue
            if in_string:
                continue
            if char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
                if depth == 0:
                    try:
                        return json.loads(text[start : index + 1])
                    except Exception:
                        return None
        return None

    def execute_llm_intent(self, intent, original_message="", chat_arm=False):
        """Validate an LLM JSON intent and dispatch it to the deterministic chat routers.

        Nothing is executed when confidence < 0.75, the intent is "no_action"/"clarify"/empty, or parameters are
        not a dict. Hardware actions still pass the Level-1 chat gates (control level + chat arm).

        Args:
            intent (dict): LLM intent with keys "intent" (str), "confidence" (float), "parameters" (dict).
            original_message (str, optional): original user text (currently unused). Defaults to "".
            chat_arm (bool, optional): chat actions armed by the operator. Defaults to False.

        Returns:
            str: markdown reply describing the result, rejection or safe failure.
        """
        name = str(intent.get("intent", "")).strip().lower()
        params = intent.get("parameters") or {}
        try:
            confidence = float(intent.get("confidence", 0.0))
        except Exception:
            confidence = 0.0
        if confidence < 0.75 or name in ("", "no_action", "clarify"):
            reason = params.get("reason") if isinstance(params, dict) else ""
            return (
                "LLM intent mode did not execute anything. "
                "The request was not mapped to a known action with enough confidence"
                "{}".format(": {}.".format(reason) if reason else ".")
            )
        if not isinstance(params, dict):
            return "LLM intent mode rejected the response: parameters must be a JSON object."

        try:
            if name == "set_parameter":
                return self.execute_llm_set_parameter_intent(params, chat_arm=chat_arm)
            if name == "set_offsets_xy":
                value = str(params.get("value", "")).strip()
                return self.route_absolute_offset_xy_write(
                    "set offset x and y to {}".format(value),
                    chat_arm=chat_arm,
                )
            if name == "shift_image":
                amount = str(params.get("amount", "")).strip()
                direction = str(params.get("direction", "")).strip().lower()
                return self.route_relative_offset_shift(
                    "shift image {} {}".format(amount, direction),
                    chat_arm=chat_arm,
                )
            if name == "set_scan_geometry":
                return self.execute_llm_scan_geometry_intent(params, chat_arm=chat_arm)
            if name == "start_scan":
                return self.execute_chat_level1_action(
                    "start scan",
                    "startscan",
                    chat_arm,
                    lambda: self.start_scan(arm=True),
                )
            if name == "restart_scan":
                return self.execute_chat_level1_action(
                    "restart scan",
                    "stopscan -> wait/autosave check -> startscan",
                    chat_arm,
                    lambda: self.restart_scan(arm=True),
                )
            if name == "stop_scan":
                return self.execute_chat_level1_action(
                    "stop scan",
                    "stopscan",
                    chat_arm,
                    lambda: self.stop_scan(arm=True),
                )
            if name == "read_parameter":
                return self.execute_llm_read_parameter_intent(params)
            if name == "analyze_scan":
                return self.try_chat_scan_analysis("analyze current scan")
            if name == "load_tip_pulse":
                pulse = str(params.get("pulse", "")).strip()
                return self.direct_safety_reply(
                    "load tip pulse {}".format(pulse).strip(),
                    chat_arm=chat_arm,
                )
            if name == "load_tip_dip":
                parts = ["load tip tune"]
                if params.get("contact_bias"):
                    parts.append("contact bias {}".format(params["contact_bias"]))
                if params.get("dip_depth"):
                    parts.append("dip {}".format(params["dip_depth"]))
                if params.get("ramp_time"):
                    parts.append("ramp {}".format(params["ramp_time"]))
                return self.direct_safety_reply(" ".join(parts), chat_arm=chat_arm)
        except Exception as exc:
            return (
                "LLM intent mode failed safely while validating `{}`: {}\n\n"
                "No later action was executed."
            ).format(name, exc)

        return (
            "LLM intent mode rejected unknown intent `{}`. "
            "No hardware action was executed."
        ).format(name)

    def execute_llm_set_parameter_intent(self, params, chat_arm=False):
        """Execute an LLM "set_parameter" intent via route_parameter_write.

        Args:
            params (dict): intent parameters, "parameter" (str, e.g. "bias", "current_setpoint", "cp") and
                "value" (str, number with unit, e.g. "200 mV").
            chat_arm (bool, optional): chat actions armed by the operator. Defaults to False.

        Returns:
            str: markdown reply (write result or rejection).
        """
        aliases = {
            "bias": "bias",
            "current": "current_setpoint",
            "current_setpoint": "current_setpoint",
            "scan_speed": "scan_speed",
            "rotation": "rotation",
            "offset_x": "offset_x",
            "offset_y": "offset_y",
            "feedback_cp": "feedback_cp",
            "feedback_ci": "feedback_ci",
            "cp": "feedback_cp",
            "ci": "feedback_ci",
            "slope_x": "slope_x",
            "slope_y": "slope_y",
        }
        parameter = aliases.get(str(params.get("parameter", "")).strip().lower())
        value = str(params.get("value", "")).strip()
        if not parameter or parameter not in PARAM_SPECS:
            return "LLM intent mode rejected an unknown parameter. No hardware action was executed."
        if not value:
            return "LLM intent mode rejected an empty parameter value. No hardware action was executed."
        alias = PARAM_SPECS[parameter]["aliases"][0]
        return self.route_parameter_write(
            "set {} to {}".format(alias, value),
            parameter,
            chat_arm=chat_arm,
        )

    def execute_llm_scan_geometry_intent(self, params, chat_arm=False):
        """Execute an LLM "set_scan_geometry" intent as a Level-1 chat plan.

        Args:
            params (dict): intent parameters, optional "range" (str with length unit), "points" (int) and
                "rotation" (str, deg).
            chat_arm (bool, optional): chat actions armed by the operator. Defaults to False.

        Returns:
            str: markdown reply (plan result or rejection).
        """
        plan = []
        range_text = str(params.get("range", "")).strip()
        points = params.get("points", None)
        rotation_text = str(params.get("rotation", "")).strip()
        if range_text or points is not None:
            text = "set scan geometry"
            if range_text:
                text += " {}".format(range_text)
            if points is not None:
                text += " {} points".format(points)
            parsed = self.parse_scan_geometry_request(text)
            if parsed is None:
                return (
                    "LLM intent mode rejected scan geometry because range/points "
                    "could not be parsed with valid units."
                )
            range_A, point_count = parsed
            plan.append(
                {
                    "action_name": "scan geometry",
                    "target": "{} A, {} points".format(range_A, point_count),
                    "callback": lambda range_A=range_A, point_count=point_count: self.set_scan_geometry(
                        range_A,
                        point_count,
                        arm=True,
                    ),
                }
            )
        if rotation_text:
            target = self.resolve_rotation_target_deg("rotation {}".format(rotation_text))
            if target is None:
                return "LLM intent mode rejected scan rotation because it was not parseable."
            plan.append(
                {
                    "action_name": "scan rotation",
                    "target": "{} deg".format(self.fmt6(target)),
                    "callback": lambda target=target: self.set_rotation(target, arm=True),
                }
            )
        if not plan:
            return "LLM intent mode rejected empty scan geometry. No hardware action was executed."
        return self.execute_chat_level1_plan(plan, chat_arm=chat_arm)

    def execute_llm_read_parameter_intent(self, params):
        """Execute an LLM "read_parameter" intent (read-only).

        Args:
            params (dict): intent parameters with "parameter" (str: a PARAM_SPECS key/alias, "scan_geometry" or
                "all").

        Returns:
            str: markdown readback table or an error message.
        """
        parameter = str(params.get("parameter", "")).strip().lower()
        if parameter in ("all", "scan_geometry", "geometry"):
            return self.format_parameter_readback(list(KNOWN_READBACK_REFS))
        aliases = {
            "bias": "bias",
            "current": "current_setpoint",
            "current_setpoint": "current_setpoint",
            "scan_speed": "scan_speed",
            "rotation": "rotation",
            "offset_x": "offset_x",
            "offset_y": "offset_y",
            "feedback_cp": "feedback_cp",
            "feedback_ci": "feedback_ci",
            "slope_x": "slope_x",
            "slope_y": "slope_y",
        }
        key = aliases.get(parameter)
        if not key or key not in PARAM_SPECS:
            return "LLM intent mode could not map that readback to a known parameter."
        return self.format_parameter_readback(
            [(PARAM_SPECS[key]["label"], PARAM_SPECS[key]["refname"])]
        )

    def route_chat_intent(self, text, chat_arm=False):
        """Deterministic chat router for help, tip GVP actions, tip loop, analysis, scan, monitor and parameters.

        Updates ``self.chat_context["last_action_domain"]`` for context-dependent follow-ups.

        Args:
            text (str): user chat text.
            chat_arm (bool, optional): chat actions armed by the operator. Defaults to False.

        Returns:
            str | None: markdown reply, or None if no deterministic intent matched.
        """
        text_l = text.lower().strip()
        if not text_l:
            return None
        if re.search(r"\b(what can you do|help|capabilit(?:y|ies)|actions?|commands?)\b", text_l):
            if any(word in text_l for word in ("chat", "router", "action", "hardware", "microscope")):
                return CHAT_ROUTER_HELP.strip() + "\n\n```json\n{}\n```".format(
                    json.dumps(self.chat_router_capabilities(), indent=2)
                )
        tip_gvp_reply = self.route_tip_gvp_intent(text, chat_arm=chat_arm)
        if tip_gvp_reply is not None:
            return tip_gvp_reply
        tip_loop_reply = self.route_tip_tune_loop_intent(text, chat_arm=chat_arm)
        if tip_loop_reply is not None:
            return tip_loop_reply
        if self.looks_like_tip_or_scan_analysis(text_l):
            self.chat_context["last_action_domain"] = "analysis"
            return self.try_chat_scan_analysis(text)
        restart_reply = self.route_restart_scan_intent(text_l, chat_arm=chat_arm)
        if restart_reply is not None:
            return restart_reply
        compound_reply = self.route_compound_level1_intent(text, chat_arm=chat_arm)
        if compound_reply is not None:
            return compound_reply
        scan_action = self.infer_scan_action(text_l)
        if scan_action:
            self.chat_context["last_action_domain"] = "scan"
            return self.execute_chat_level1_action(
                "{} scan".format(scan_action),
                "{}scan".format(scan_action),
                chat_arm,
                lambda: self.start_scan(arm=True)
                if scan_action == "start"
                else self.stop_scan(arm=True),
            )
        if self.looks_like_live_monitor_read(text_l):
            self.chat_context["last_action_domain"] = "monitor"
            return self.format_live_monitor_readback()
        offset_shift_reply = self.route_relative_offset_shift(text, chat_arm=chat_arm)
        if offset_shift_reply is not None:
            return offset_shift_reply
        if self.looks_like_write_request(text_l):
            keys = self.infer_parameter_keys(text_l, allow_context=True)
            if self.looks_like_scan_geometry_request(text_l):
                return self.route_scan_geometry_write(text, chat_arm=chat_arm)
            absolute_offset_xy_reply = self.route_absolute_offset_xy_write(
                text,
                chat_arm=chat_arm,
            )
            if absolute_offset_xy_reply is not None:
                return absolute_offset_xy_reply
            if keys:
                writable_keys = [
                    key for key in keys if PARAM_SPECS.get(key, {}).get("write")
                ]
                if len(writable_keys) > 1:
                    plan = []
                    for key in writable_keys:
                        entry = self.build_parameter_write_plan_entry(text, key)
                        if isinstance(entry, str):
                            return entry
                        if entry:
                            plan.append(entry)
                    if plan:
                        return self.execute_chat_level1_plan(plan, chat_arm=chat_arm)
                return self.route_parameter_write(text, keys[0], chat_arm=chat_arm)
            if self.context_parameter_key():
                return self.route_parameter_write(
                    text,
                    self.context_parameter_key(),
                    chat_arm=chat_arm,
                )
        if self.looks_like_read_request(text_l):
            keys = self.infer_parameter_keys(text_l, allow_context=True)
            if keys or self.looks_like_scan_geometry_request(text_l):
                self.chat_context["last_action_domain"] = "readback"
                if self.looks_like_scan_geometry_request(text_l):
                    return self.format_parameter_readback(list(KNOWN_READBACK_REFS))
                return self.format_parameter_readback(
                    [(PARAM_SPECS[key]["label"], PARAM_SPECS[key]["refname"]) for key in keys]
                )
        return None

    def route_tip_gvp_intent(self, text, chat_arm=False):
        """Route "tip pulse" / "tip dip/tune" chat requests to GVP load or load+execute.

        Loading needs a load/prepare verb; execution additionally needs the exact
        ``gvp_execute_extra_confirmation`` phrase. Otherwise only the parsed parameters are explained.
        Requests mentioning process/loop/improve/planner are left to route_tip_tune_loop_intent.

        Args:
            text (str): user chat text.
            chat_arm (bool, optional): chat actions armed by the operator. Defaults to False.

        Returns:
            str | None: markdown reply, or None if the text is not a tip pulse/dip request.
        """
        text_l = text.lower().strip()
        if any(word in text_l for word in ("process", "loop", "improve", "improvement", "planner")):
            return None
        wants_pulse = (
            "pulse tip" in text_l
            or "tip pulse" in text_l
            or ("tip" in text_l and "pulse" in text_l)
        )
        wants_dip = (
            "dip tip" in text_l
            or "tip dip" in text_l
            or "tune tip" in text_l
            or "tip tune" in text_l
            or "fine tune" in text_l
            or ("tip" in text_l and any(word in text_l for word in ("dip", "tune", "tuning")))
        )
        if not (wants_pulse or wants_dip):
            return None
        self.chat_context["last_action_domain"] = "gvp_tip_action"
        execute_requested = self.safety_limits()["gvp_execute_extra_confirmation"].lower() in text_l
        load_requested = bool(re.search(r"\b(load|prepare|setup|set up)\b", text_l))
        if wants_pulse:
            params = self.parse_tip_pulse_chat_parameters(text)
            action_label = "tip bias pulse GVP"
            load_callback = lambda params=params: self.load_bias_pulse(
                params["pulse_du_V"],
                arm=True,
            )
        else:
            params = self.parse_tip_dip_chat_parameters(text)
            action_label = "tip fine-tune Z-dip GVP" if params["fine_tune"] else "tip tune Z-dip GVP"
            load_callback = lambda params=params: self.load_tip_tune_gvp(
                params["contact_bias_V"],
                params["dip_depth_A"],
                params["ramp_time_s"],
                arm=True,
            )
        if execute_requested:
            return self.execute_chat_gvp_tip_action(
                action_label,
                params,
                load_callback,
                chat_arm=chat_arm,
            )
        if load_requested:
            return self.execute_chat_level1_action(
                "load {}".format(action_label),
                params,
                chat_arm,
                load_callback,
            )
        return (
            "I understood this as `{}`.\n\n"
            "Parameters I would use:\n\n```json\n{}\n```\n\n"
            "To load only, use a phrase like `load {}` with Control Level 1+ "
            "and chat arm checked. To load and execute from chat, include the "
            "exact confirmation phrase `{}`. Execution is a live GVP tip action."
        ).format(
            action_label,
            json.dumps(params, indent=2),
            action_label,
            self.safety_limits()["gvp_execute_extra_confirmation"],
        )

    def parse_tip_pulse_chat_parameters(self, text):
        """Parse the tip bias pulse amplitude from chat text and clamp it to the Level-1 limit.

        Args:
            text (str): user chat text, e.g. "load tip pulse 2.5 V".

        Returns:
            dict: "kind" (str, "bias_pulse"), "pulse_du_V" (float, V), "max_abs_pulse_du_V" (float, V),
            "note" (str).
        """
        text_l = text.lower()
        pulse = float(self.controller_default("gvp_defaults.bias_pulse_du_V", 2.0))
        match = re.search(r"([-+]?\d+(?:\.\d+)?)\s*v", text_l)
        if match:
            pulse = float(match.group(1))
        max_pulse = float(self.safety_limits()["level1_max_abs_gvp_bias_pulse_du_V"])
        pulse = max(-max_pulse, min(max_pulse, pulse))
        return {
            "kind": "bias_pulse",
            "pulse_du_V": pulse,
            "max_abs_pulse_du_V": max_pulse,
            "note": (
                "Default tip pulse is {} V; Level 1 caps pulse du at +/-{} V."
            ).format(self.controller_default("gvp_defaults.bias_pulse_du_V", 2.0), max_pulse),
        }

    def parse_tip_dip_chat_parameters(self, text):
        """Parse tip Z-dip (tune / fine tune) parameters from chat text, using config defaults and clamps.

        Args:
            text (str): user chat text, e.g. "tip tune 5 A contact bias 0.1 V ramp 20 s".

        Returns:
            dict: "kind" (str, "tip_z_dip"), "fine_tune" (bool), "dip_depth_A" (float, A, >= 0),
            "contact_bias_V" (float, V), "ramp_time_s" (float, s, vector 2/4 ramp time), "note" (str).
        """
        text_l = text.lower()
        fine_tune = "fine tune" in text_l or "finetune" in text_l
        dip_depth = float(
            self.controller_default(
                "gvp_defaults.tip_fine_tune_dip_depth_A"
                if fine_tune
                else "gvp_defaults.tip_dip_depth_A",
                4.0 if fine_tune else 5.0,
            )
        )
        contact_bias = float(self.controller_default("gvp_defaults.tip_contact_bias_V", 0.0))
        match = re.search(r"([-+]?\d+(?:\.\d+)?)\s*a\b", text_l)
        if match:
            dip_depth = abs(float(match.group(1)))
        match = re.search(r"(?:contact bias|contact voltage|at contact)\D*([-+]?\d+(?:\.\d+)?)\s*v", text_l)
        if match:
            contact_bias = float(match.group(1))
        ramp_time = float(self.controller_default("gvp_defaults.tip_ramp_time_s", 30.0))
        match = re.search(r"(?:ramp(?: time)?|vec\s*[24]\s*time)\D*([-+]?\d+(?:\.\d+)?)\s*s", text_l)
        if match:
            ramp_time = float(match.group(1))
        dip_depth = self.clamp_config_value(
            dip_depth,
            "gvp_defaults.tip_dip_depth_range_A",
            [0.0, 25.0],
        )
        contact_bias = self.clamp_config_value(
            contact_bias,
            "gvp_defaults.tip_contact_bias_range_V",
            [-1.0, 1.0],
        )
        ramp_time = self.clamp_config_value(
            ramp_time,
            "gvp_defaults.tip_ramp_time_range_s",
            [1.0, 60.0],
        )
        return {
            "kind": "tip_z_dip",
            "fine_tune": fine_tune,
            "dip_depth_A": dip_depth,
            "contact_bias_V": contact_bias,
            "ramp_time_s": ramp_time,
            "note": (
                "Fine tune means the most gentle default dip, 4 A. "
                "Normal tune/dip default is 5 A. Contact bias defaults to 0 V. "
                "Vec 2/4 ramp time defaults to 30 s and is capped to 1..60 s."
            ),
        }

    def execute_chat_gvp_tip_action(self, action_label, params, load_callback, chat_arm=False):
        """Load and execute a GVP tip action from chat after the Level-1 chat gates.

        Execution waits up to clamp(2 * ramp_time_s + extra, execute_wait_min_s, execute_wait_max_s) seconds.

        Args:
            action_label (str): human-readable action name for replies.
            params (dict): parsed parameters (see parse_tip_pulse/dip_chat_parameters); "ramp_time_s" (s) is used
                for the wait time.
            load_callback (Callable[[], dict]): loads the GVP program; returns a report dict (may contain "error",
                "blocked" or "cancelled").
            chat_arm (bool, optional): chat actions armed by the operator. Defaults to False.

        Returns:
            str: markdown reply with a JSON block {"parameters", "load", "execute"} or a refusal.
        """
        if self.control_level < 1:
            return (
                "I did not execute {}. Chat Level 1 actions require Control "
                "Level 1 or higher, plus the chat arm checkbox."
            ).format(action_label)
        if not chat_arm:
            return (
                "I did not execute {}. To allow this Level 1 chat action, "
                "check 'Arm Level 1 chat actions' in the Chat tab and submit "
                "the request again."
            ).format(action_label)
        load_result = load_callback()
        if isinstance(load_result, dict) and (
            load_result.get("error")
            or load_result.get("blocked")
            or load_result.get("cancelled")
        ):
            return (
                "I stopped before executing {}; loading failed or was gated.\n\n"
                "```json\n{}\n```"
            ).format(action_label, json.dumps(self.jsonable({"parameters": params, "load": load_result}), indent=2))
        fig, execute_report = self.execute_loaded_gvp_with_plot(
            self.safety_limits()["gvp_execute_extra_confirmation"],
            min(
                float(self.controller_default("gvp_defaults.execute_wait_max_s", 300.0)),
                max(
                    float(self.controller_default("gvp_defaults.execute_wait_min_s", 180.0)),
                    2.0 * float(params.get("ramp_time_s", 30.0))
                    + float(self.controller_default("gvp_defaults.execute_wait_extra_s", 60.0)),
                ),
            ),
            arm=True,
        )
        if isinstance(execute_report, dict) and (
            execute_report.get("error")
            or execute_report.get("blocked")
            or execute_report.get("cancelled")
        ):
            return (
                "Loaded {}, but execution failed or was gated.\n\n"
                "```json\n{}\n```"
            ).format(
                action_label,
                json.dumps(
                    self.jsonable(
                        {
                            "parameters": params,
                            "load": load_result,
                            "execute": execute_report,
                        }
                    ),
                    indent=2,
                ),
            )
        return (
            "{} loaded and executed through the Level 1 chat GVP gate.\n\n"
            "```json\n{}\n```"
        ).format(
            action_label.capitalize(),
            json.dumps(
                self.jsonable(
                    {
                        "parameters": params,
                        "load": load_result,
                        "execute": execute_report,
                    }
                ),
                indent=2,
            ),
        )

    def route_tip_tune_loop_intent(self, text, chat_arm=False):
        """Route requests to start the Tip Tune Planner loop; requires the exact TIP_LOOP_CONFIRMATION phrase.

        Args:
            text (str): user chat text.
            chat_arm (bool, optional): chat actions armed by the operator. Defaults to False.

        Returns:
            str | None: markdown reply (instructions or loop result), or None if not a tip-loop request.
        """
        text_l = text.lower().strip()
        wants_tip_loop = (
            any(
                phrase in text_l
                for phrase in (
                    "initiate improve tip process",
                    "initiate tip improvement",
                    "start tip improvement",
                    "run tip improvement",
                    "start tip tune",
                    "run tip tune",
                    "start tip tuning",
                    "run tip tuning",
                    "tip tune planner",
                    "tip tuning loop",
                    "tip improvement loop",
                    "improve tip process",
                )
            )
            or (
                "tip" in text_l
                and any(word in text_l for word in ("improve", "improvement", "tune", "tuning"))
                and any(word in text_l for word in ("initiate", "start", "run", "execute", "begin", "loop", "process"))
            )
        )
        if not wants_tip_loop:
            return None
        self.chat_context["last_action_domain"] = "tip_tune_planner"
        phrase = self.TIP_LOOP_CONFIRMATION
        if phrase.lower() not in text_l:
            return (
                "I did not start the Tip Tune Planner loop yet. This is a live "
                "Level 1 hardware workflow: it can start scans, stop scans, move "
                "ScanX/ScanY to a clean candidate, load/execute gentle GVP tip "
                "actions, and repeat.\n\n"
                "To run it from chat, set Control Level 1+, check 'Arm Level 1 "
                "chat actions', and include this exact confirmation phrase in "
                "your request: `{}`.\n\n"
                "Default chat loop parameters: max cycles 2, channel 0, minimum "
                "140 lines, 700 A range, 400 points, max large hazards 8, "
                "max |dFreq| 4 Hz, no automatic offset shift."
            ).format(phrase)
        return self.execute_chat_tip_tune_loop(text, chat_arm=chat_arm)

    def execute_chat_tip_tune_loop(self, text, chat_arm=False):
        """Run the Tip Tune Planner loop from chat after the Level-1 chat gates.

        Stores the loop report in ``self.tip_planner_state["last_chat_loop_report"]``.

        Args:
            text (str): user chat text (loop parameters parsed by parse_tip_loop_chat_parameters).
            chat_arm (bool, optional): chat actions armed by the operator. Defaults to False.

        Returns:
            str: markdown reply with a JSON block {"parameters", "report"} or a refusal.
        """
        if self.control_level < 1:
            return (
                "I did not execute the Tip Tune Planner loop. Chat Level 1 "
                "actions require Control Level 1 or higher, plus the chat arm checkbox."
            )
        if not chat_arm:
            return (
                "I did not execute the Tip Tune Planner loop. To allow this "
                "Level 1 chat action, check 'Arm Level 1 chat actions' in the "
                "Chat tab and submit the request again."
            )
        params = self.parse_tip_loop_chat_parameters(text)
        fig, progress, report = self.run_tip_planner_loop(
            params["max_cycles"],
            params["channel"],
            params["min_lines"],
            params["range_A"],
            params["points"],
            params["max_large_hazards"],
            params["max_abs_dfreq_Hz"],
            params["auto_shift_on_blobs"],
            params["shift_direction"],
            self.TIP_LOOP_CONFIRMATION,
            True,
        )
        # Keep the latest figures reachable through normal GUI state/report
        # paths; chat itself returns the structured JSON summary.
        self.tip_planner_state["last_chat_loop_report"] = report
        if isinstance(report, dict) and (report.get("error") or report.get("blocked") or report.get("cancelled")):
            return (
                "Tip Tune Planner loop did not start or stopped with a gate/error.\n\n"
                "```json\n{}\n```"
            ).format(json.dumps(self.jsonable({"parameters": params, "report": report}), indent=2))
        return (
            "Tip Tune Planner loop started through the Level 1 chat action gate.\n\n"
            "```json\n{}\n```"
        ).format(json.dumps(self.jsonable({"parameters": params, "report": report}), indent=2))

    def parse_tip_loop_chat_parameters(self, text):
        """Parse Tip Tune Planner loop parameters from chat text, clamped to configured ranges.

        Defaults come from "controller.tip_loop_defaults"; ranges from "controller.tip_loop_ranges.*".

        Args:
            text (str): user chat text.

        Returns:
            dict: "max_cycles" (int), "channel" (int), "min_lines" (int), "range_A" (float, A), "points" (int),
            "max_large_hazards" (int), "max_abs_dfreq_Hz" (float, Hz), "auto_shift_on_blobs" (bool),
            "shift_direction" (str, e.g. "image_left_below"), plus any extra configured defaults.
        """
        text_l = text.lower()
        params = dict(self.controller_default("tip_loop_defaults", {}))
        params.setdefault("max_cycles", 2)
        params.setdefault("channel", 0)
        params.setdefault("min_lines", 140)
        params.setdefault("range_A", 700.0)
        params.setdefault("points", 400)
        params.setdefault("max_large_hazards", 8)
        params.setdefault("max_abs_dfreq_Hz", 4.0)
        params["auto_shift_on_blobs"] = bool(
            params.get("auto_shift_on_blobs", False)
            or re.search(r"\b(auto ?shift|shift offset|search offset)\b", text_l)
        )
        params.setdefault("shift_direction", "image_left_below")
        match = re.search(r"\b(?:max cycles|cycles?)\D+(\d+)", text_l)
        if match:
            lo, hi = self.controller_default("tip_loop_ranges.max_cycles", [1, 6])
            params["max_cycles"] = max(int(lo), min(int(hi), int(match.group(1))))
        match = re.search(r"\b(?:channel|ch)\D+(\d+)", text_l)
        if match:
            lo, hi = self.controller_default("tip_loop_ranges.channel", [0, 8])
            params["channel"] = max(int(lo), min(int(hi), int(match.group(1))))
        match = re.search(r"\b(?:lines?|minimum lines|min lines)\D+(\d+)", text_l)
        if match:
            lo, hi = self.controller_default("tip_loop_ranges.min_lines", [20, 400])
            params["min_lines"] = max(int(lo), min(int(hi), int(match.group(1))))
        match = re.search(r"(\d+(?:\.\d+)?)\s*(?:a|ang|angstrom|angstroms)\b", text_l)
        if match:
            lo, hi = self.controller_default("tip_loop_ranges.range_A", [100.0, 1200.0])
            params["range_A"] = max(float(lo), min(float(hi), float(match.group(1))))
        match = re.search(r"\b(?:points?|px)\D+(\d+)", text_l)
        if match:
            lo, hi = self.controller_default("tip_loop_ranges.points", [64, 5000])
            params["points"] = max(int(lo), min(int(hi), int(match.group(1))))
        match = re.search(r"\b(?:large hazards?|hazards?|large blobs?)\D+(\d+)", text_l)
        if match:
            lo, hi = self.controller_default("tip_loop_ranges.max_large_hazards", [1, 30])
            params["max_large_hazards"] = max(int(lo), min(int(hi), int(match.group(1))))
        match = re.search(r"\b(?:dfreq|dfr|frequency)\D+(\d+(?:\.\d+)?)", text_l)
        if match:
            lo, hi = self.controller_default("tip_loop_ranges.max_abs_dfreq_Hz", [0.5, 20.0])
            params["max_abs_dfreq_Hz"] = max(float(lo), min(float(hi), float(match.group(1))))
        for direction in (
            "image_left_below",
            "image_right_below",
            "image_left_above",
            "image_right_above",
            "image_left",
            "image_right",
            "image_up",
            "image_down",
        ):
            if direction.replace("_", " ") in text_l or direction in text_l:
                params["shift_direction"] = direction
                break
        return params

    def route_compound_level1_intent(self, text, chat_arm=False):
        """Route combined requests such as "set bias 1 V and start scan" into one Level-1 plan.

        Args:
            text (str): user chat text.
            chat_arm (bool, optional): chat actions armed by the operator. Defaults to False.

        Returns:
            str | None: markdown reply, or None when the text has no scan action plus writable parameter/geometry.
        """
        text_l = text.lower().strip()
        scan_action = self.infer_scan_action(text_l)
        if not scan_action:
            return None
        keys = [
            key for key in self.infer_parameter_keys(text_l, allow_context=False)
            if PARAM_SPECS.get(key, {}).get("write")
        ]
        has_geometry = self.looks_like_scan_geometry_request(text_l)
        if not keys and not has_geometry:
            return None
        plan = []
        if has_geometry:
            parsed = self.parse_scan_geometry_request(text)
            if parsed is None:
                return (
                    "I did not change scan geometry. Include explicit units, "
                    "for example `700 A`, `400 points`, or `70 nm 400 px`."
                )
            range_A, points = parsed
            plan.append(
                {
                    "action_name": "scan geometry",
                    "target": "{} A, {} points".format(range_A, points),
                    "callback": lambda range_A=range_A, points=points: self.set_scan_geometry(
                        range_A,
                        points,
                        arm=True,
                    ),
                }
            )
        for key in keys:
            entry = self.build_parameter_write_plan_entry(text, key)
            if isinstance(entry, str):
                return entry
            if entry:
                plan.append(entry)
        if not plan:
            return None
        if scan_action == "start":
            plan.append(
                {
                    "action_name": "start scan",
                    "target": "startscan",
                    "callback": lambda: self.start_scan(arm=True),
                }
            )
        else:
            plan.append(
                {
                    "action_name": "stop scan",
                    "target": "stopscan",
                    "callback": lambda: self.stop_scan(arm=True),
                }
            )
        self.chat_context["last_action_domain"] = "scan"
        return self.execute_chat_level1_plan(plan, chat_arm=chat_arm)

    def build_parameter_write_plan_entry(self, text, key):
        """Validate one parameter write from chat text and build a Level-1 plan entry (no hardware access).

        Applies the Level-1 safety limits (bias, current, rotation, slope, CP/CI range). Relative requests use a
        live readback of the current value.

        Args:
            text (str): user chat text containing the target value and unit.
            key (str): PARAM_SPECS key, e.g. "bias", "current_setpoint", "scan_speed", "rotation", "offset_x",
                "offset_y", "slope_x", "slope_y", "feedback_cp", "feedback_ci".

        Returns:
            dict | str | None: plan entry {"action_name" (str), "target" (str | float), "callback"
            (Callable[[], Any]) performing the write}; a str refusal/missing-unit message; or None if the key is
            not writable.
        """
        spec = PARAM_SPECS.get(key)
        if not spec or not spec.get("write"):
            return None
        write_kind = spec["write"]
        if write_kind == "bias":
            target = self.resolve_voltage_target_V(
                text,
                current_refname=spec["refname"],
                percent_ok=True,
            )
            if target is None:
                if self.is_relative_request(text):
                    return "I did not change the bias. Relative bias changes need a valid current bias readback and an explicit voltage unit, for example `increase bias by 25 mV`."
                return self.missing_unit_message("bias", "`0.234 V` or `200 mV`")
            if abs(target) > self.safety_limits()["level1_max_abs_bias_V"]:
                return (
                    "I did not change the bias. A target of {:.6g} V is outside "
                    "the Level 1 automatic limit of +/-1 V."
                ).format(target)
            return {
                "action_name": "bias",
                "target": "{} V".format(self.fmt6(target)),
                "callback": lambda target=target: self.set_bias(target, arm=True),
            }
        if write_kind == "current":
            target_nA = self.resolve_current_target_nA(text, spec["refname"])
            if target_nA is None:
                if self.is_relative_request(text):
                    return "I did not change the current setpoint. Relative current changes need a valid current readback and an explicit unit, for example `increase current by 2 pA`."
                return self.missing_unit_message("current setpoint", "`10 pA` or `0.01 nA`")
            if target_nA > self.safety_limits()["level1_max_current_nA"]:
                return (
                    "I did not change the current setpoint. The requested value "
                    "is {:.6g} nA, above the Level 1 automatic limit of {:.6g} nA."
                ).format(target_nA, self.safety_limits()["level1_max_current_nA"])
            return {
                "action_name": "current setpoint",
                "target": "{} nA".format(self.fmt6(target_nA)),
                "callback": lambda target_nA=target_nA: self.set_current(
                    target_nA,
                    "nA",
                    arm=True,
                ),
            }
        if write_kind == "scan_speed":
            target = self.resolve_scan_speed_target_A_s(
                text,
                current_refname=spec["refname"],
                percent_ok=True,
                relative_words={"faster": 1.2, "slower": 0.8},
            )
            if target is None:
                if self.is_relative_request(text) or re.search(r"\b(faster|slower)\b", text.lower()):
                    return "I did not change the scan speed. A relative speed change needs a valid current scan-speed readback first."
                return self.missing_unit_message("scan speed", "`700 A/s` or `70 nm/s`")
            range_A = self.read_float_parameter("RangeX", fallback=700.0)
            return {
                "action_name": "scan speed",
                "target": "{} A/s".format(self.fmt6(target)),
                "callback": lambda target=target, range_A=range_A: self.set_scan_speed(
                    target,
                    range_A,
                    arm=True,
                ),
            }
        if write_kind == "rotation":
            target = self.resolve_rotation_target_deg(text)
            if target is None:
                return "I did not change scan rotation. Use an absolute angle, for example `45 deg` or `90`."
            lo, hi = self.safety_limits()["level1_rotation_deg"]
            if not (float(lo) <= target <= float(hi)):
                return "I did not change scan rotation. Level 1 allows {}..{} deg.".format(lo, hi)
            return {
                "action_name": "scan rotation",
                "target": "{} deg".format(self.fmt6(target)),
                "callback": lambda target=target: self.set_rotation(target, arm=True),
            }
        if write_kind in ("offset_x", "offset_y"):
            axis = "x" if write_kind == "offset_x" else "y"
            target = self.resolve_offset_target_A(text, axis)
            if target is None:
                return self.missing_unit_message(
                    "Offset{}".format(axis.upper()),
                    "`100 A` or `10 nm`",
                )
            return {
                "action_name": "Offset{}".format(axis.upper()),
                "target": "{} A".format(self.fmt6(target)),
                "callback": lambda target=target, axis=axis: self.set_offset_axis(
                    axis,
                    target,
                    arm=True,
                ),
            }
        if write_kind in ("slope_x", "slope_y"):
            target = self.resolve_slope_target_A_per_A(text, current_refname=spec["refname"])
            if target is None:
                if self.is_relative_request(text):
                    return "I did not change {}. A relative change needs a valid current readback first.".format(
                        spec["label"]
                    )
                return self.missing_unit_message(spec["label"], "`0.01 A/A`")
            if abs(target) > self.safety_limits()["level1_max_abs_scan_slope"]:
                return "I did not change {}. Level 1 allows abs(slope) <= {}.".format(
                    spec["label"],
                    self.safety_limits()["level1_max_abs_scan_slope"],
                )
            return {
                "action_name": spec["label"],
                "target": target,
                "callback": lambda target=target, write_kind=write_kind: self.set_scan_slope(
                    slope_x=target if write_kind == "slope_x" else None,
                    slope_y=target if write_kind == "slope_y" else None,
                    arm=True,
                ),
            }
        if write_kind in ("feedback_cp", "feedback_ci"):
            target = self.resolve_db_target(text, current_refname=spec["refname"])
            if target is None:
                if self.is_relative_request(text):
                    return "I did not change {}. A relative change needs a valid current readback first.".format(
                        spec["label"]
                    )
                return self.missing_unit_message(spec["label"], "`-90 dB`")
            limits = self.safety_limits()["level1_feedback_cp_ci_range_dB"]
            if not (limits[0] <= target <= limits[1]):
                return (
                    "I did not change {}. Level 1 allows {}..{} dB."
                ).format(spec["label"], limits[0], limits[1])
            other_key = "feedback_ci" if write_kind == "feedback_cp" else "feedback_cp"
            other = self.read_float_parameter(PARAM_SPECS[other_key]["refname"], fallback=-90.0)
            cp = target if write_kind == "feedback_cp" else other
            ci = target if write_kind == "feedback_ci" else other
            return {
                "action_name": "feedback CP/CI",
                "target": "CP {}, CI {}".format(self.fmt6(cp), self.fmt6(ci)),
                "callback": lambda cp=cp, ci=ci: self.set_feedback_cp_ci(cp, ci, arm=True),
            }
        return None

    def chat_router_capabilities(self):
        """Describe the deterministic chat router capabilities (for the help reply).

        Returns:
            dict: "control_level" (int), "live_mode" (bool), "level1_writes" (dict key -> {label, unit,
            aliases}), "level1_actions" (list[str]), "readbacks" (dict key -> {label, refname, unit}),
            "safety_limits" (dict).
        """
        return {
            "control_level": self.control_level,
            "live_mode": self.live,
            "level1_writes": {
                key: {
                    "label": spec["label"],
                    "unit": spec["unit"],
                    "aliases": list(spec["aliases"]),
                }
                for key, spec in PARAM_SPECS.items()
                if spec.get("write")
            },
            "level1_actions": ["start scan", "stop scan"],
            "readbacks": {
                key: {
                    "label": spec["label"],
                    "refname": spec["refname"],
                    "unit": spec["unit"],
                }
                for key, spec in PARAM_SPECS.items()
            },
            "safety_limits": self.safety_limits(),
        }

    def looks_like_tip_or_scan_analysis(self, text_l):
        """Heuristic: does the text ask for a tip/scan analysis (tip shape, double tip, analyze scan, ...)?

        Args:
            text_l (str): lower-cased user text.

        Returns:
            bool: True if an analysis request is detected.
        """
        return (
            any(
                phrase in text_l
                for phrase in (
                    "tip shape",
                    "tip quality",
                    "tip assessment",
                    "tip analysis",
                    "double tip",
                    "multi tip",
                    "multiple tip",
                    "autocorrelation",
                )
            )
            or (
                "scan" in text_l
                and any(
                    word in text_l
                    for word in ("analyze", "analyse", "analysis", "assess", "evaluate", "check")
                )
            )
        )

    def looks_like_microscope_intent_request(self, text_l):
        """Heuristic: does the text mention microscope terms worth sending to the LLM intent parser?

        Args:
            text_l (str): lower-cased user text.

        Returns:
            bool: True if any microscope keyword (bias, scan, tip, offset, set, read, ...) is present.
        """
        return bool(
            re.search(
                r"\b("
                r"bias|voltage|volt|millivolt|sample|tunnel|current|setpoint|"
                r"scan|scanning|image|offset|rotation|"
                r"feedback|cp|ci|slope|gvp|tip|pulse|dip|tune|dfreq|"
                r"start|stop|apply|set|change|adjust|shift|move|read|show|"
                r"analyze|analyse|evaluate"
                r")\b",
                text_l,
            )
        )

    def looks_like_live_monitor_read(self, text_l):
        """Heuristic: is the text a request to read the live/fast RPSPMC XYZ monitors?

        Args:
            text_l (str): lower-cased user text.

        Returns:
            bool: True if a live/fast/rpspmc/xyz word and a read/show/monitor/status word are present.
        """
        return (
            any(word in text_l for word in ("live", "fast", "rpspmc", "xyz"))
            and any(word in text_l for word in ("read", "show", "report", "monitor", "status"))
        )

    def looks_like_read_request(self, text_l):
        """Heuristic: does the text contain a read verb (read, show, get, status, what is, ...)?

        Args:
            text_l (str): lower-cased user text.

        Returns:
            bool: True if a read-style word is present.
        """
        return bool(
            re.search(
                r"\b(read|show|get|report|status|settings|what('?s| is)?|current|where|monitor)\b",
                text_l,
            )
        )

    def looks_like_write_request(self, text_l):
        """Heuristic: does the text contain a write verb (set, change, increase, faster, ...)?

        Args:
            text_l (str): lower-cased user text.

        Returns:
            bool: True if a write-style word is present.
        """
        return bool(
            re.search(
                r"\b(set|change|adjust|make|configure|apply|rotate|move|shift|increase|decrease|raise|lower|faster|slower)\b",
                text_l,
            )
        )

    def looks_like_scan_geometry_request(self, text_l):
        """Heuristic: does the text refer to scan size/range/geometry/points (e.g. "700 x 700 A")?

        Args:
            text_l (str): lower-cased user text.

        Returns:
            bool: True if a scan geometry request is detected.
        """
        return (
            "scan" in text_l
            and any(word in text_l for word in ("size", "range", "geometry", "points"))
        ) or bool(re.search(r"\b\d+\s*x\s*\d+\s*(?:a|ang|angstrom|points?)\b", text_l))

    def infer_scan_action(self, text_l):
        """Infer a start/stop scan command from the text (or from a previous scan context).

        Args:
            text_l (str): lower-cased user text.

        Returns:
            str | None: "start", "stop", or None.
        """
        mentions_scan = any(word in text_l for word in ("scan", "scanning", "image"))
        context_scan = self.chat_context.get("last_action_domain") == "scan"
        if mentions_scan or context_scan:
            if re.search(r"\b(start|begin|run|go|resume)\b", text_l):
                return "start"
            if re.search(r"\b(stop|halt|abort|end|pause)\b", text_l):
                return "stop"
        return None

    def route_restart_scan_intent(self, text_l, chat_arm=False):
        """Route "restart scan" requests to a Level-1 restart (stop, wait/autosave check, start).

        Args:
            text_l (str): lower-cased user text.
            chat_arm (bool, optional): chat actions armed by the operator. Defaults to False.

        Returns:
            str | None: markdown reply, or None if not a restart request.
        """
        if not re.search(r"\b(restart|rerun|re[- ]?start)\b", text_l):
            return None
        if not any(word in text_l for word in ("scan", "scanning", "image")):
            return None
        self.chat_context["last_action_domain"] = "scan"
        return self.execute_chat_level1_action(
            "restart scan",
            "stopscan -> wait/autosave check -> startscan",
            chat_arm,
            lambda: self.restart_scan(arm=True),
        )

    def infer_parameter_keys(self, text_l, allow_context=False):
        """Find PARAM_SPECS keys whose aliases appear in the text; remembers the first as last_parameter.

        Args:
            text_l (str): lower-cased user text.
            allow_context (bool, optional): resolve "it"/"that"/"same parameter" to the last parameter from the
                chat context. Defaults to False.

        Returns:
            list[str]: matched PARAM_SPECS keys in priority order (may be empty).
        """
        matches = []
        for key, spec in PARAM_SPECS.items():
            for alias in spec["aliases"]:
                if re.search(r"(?<![a-z0-9_-]){}(?![a-z0-9_-])".format(re.escape(alias)), text_l):
                    matches.append(key)
                    break
        if matches:
            # Prefer longer aliases already encoded by insertion order, while
            # removing duplicates without scrambling priority.
            result = []
            for key in matches:
                if key not in result:
                    result.append(key)
            self.chat_context["last_parameter"] = result[0]
            return result
        if allow_context and re.search(r"\b(it|that|same parameter|this parameter)\b", text_l):
            key = self.context_parameter_key()
            return [key] if key else []
        return []

    def context_parameter_key(self):
        """Return the last chat parameter key if it is still a valid PARAM_SPECS key.

        Returns:
            str | None: PARAM_SPECS key or None.
        """
        key = self.chat_context.get("last_parameter")
        return key if key in PARAM_SPECS else None

    def route_scan_geometry_write(self, text, chat_arm=False):
        """Parse a scan range/points request and run it as a Level-1 chat action.

        Args:
            text (str): user chat text, e.g. "set scan size 700 A 400 points".
            chat_arm (bool, optional): chat actions armed by the operator. Defaults to False.

        Returns:
            str: markdown reply (result or missing-unit refusal).
        """
        parsed = self.parse_scan_geometry_request(text)
        if parsed is None:
            return (
                "I did not change scan geometry. Include explicit units, "
                "for example `700 A`, `400 points`, or `70 nm 400 px`."
            )
        range_A, points = parsed
        self.chat_context["last_action_domain"] = "scan"
        self.chat_context["last_parameter"] = "scan_geometry"
        return self.execute_chat_level1_action(
            "scan geometry",
            "{} A, {} points".format(range_A, points),
            chat_arm,
            lambda: self.set_scan_geometry(range_A, points, arm=True),
        )

    def route_parameter_write(self, text, key, chat_arm=False):
        """Validate a single parameter write from chat text and execute it as a Level-1 chat action.

        Same validation and safety limits as build_parameter_write_plan_entry, but executes immediately through
        execute_chat_level1_action.

        Args:
            text (str): user chat text containing target value and unit.
            key (str): PARAM_SPECS key (see build_parameter_write_plan_entry).
            chat_arm (bool, optional): chat actions armed by the operator. Defaults to False.

        Returns:
            str | None: markdown reply (result or refusal), or None if the key is not writable.
        """
        spec = PARAM_SPECS.get(key)
        if not spec or not spec.get("write"):
            return None
        write_kind = spec["write"]
        text_l = text.lower()
        if write_kind == "bias":
            target = self.resolve_voltage_target_V(
                text,
                current_refname=spec["refname"],
                percent_ok=True,
            )
            if target is None:
                if self.is_relative_request(text):
                    return "I did not change the bias. Relative bias changes need a valid current bias readback and an explicit voltage unit, for example `increase bias by 25 mV`."
                return self.missing_unit_message("bias", "`0.234 V` or `200 mV`")
            if abs(target) > self.safety_limits()["level1_max_abs_bias_V"]:
                return (
                    "I did not change the bias. A target of {:.6g} V is outside "
                    "the Level 1 automatic limit of +/-1 V."
                ).format(target)
            return self.execute_chat_level1_action(
                "bias",
                "{} V".format(self.fmt6(target)),
                chat_arm,
                lambda: self.set_bias(target, arm=True),
            )
        if write_kind == "current":
            target_nA = self.resolve_current_target_nA(text, spec["refname"])
            if target_nA is None:
                if self.is_relative_request(text):
                    return "I did not change the current setpoint. Relative current changes need a valid current readback and an explicit unit, for example `increase current by 2 pA`."
                return self.missing_unit_message("current setpoint", "`10 pA` or `0.01 nA`")
            if target_nA > self.safety_limits()["level1_max_current_nA"]:
                return (
                    "I did not change the current setpoint. The requested value "
                    "is {:.6g} nA, above the Level 1 automatic limit of {:.6g} nA."
                ).format(target_nA, self.safety_limits()["level1_max_current_nA"])
            return self.execute_chat_level1_action(
                "current setpoint",
                "{} nA".format(self.fmt6(target_nA)),
                chat_arm,
                lambda: self.set_current(target_nA, "nA", arm=True),
            )
        if write_kind == "scan_speed":
            target = self.resolve_scan_speed_target_A_s(
                text,
                current_refname=spec["refname"],
                percent_ok=True,
                relative_words={"faster": 1.2, "slower": 0.8},
            )
            if target is None:
                if self.is_relative_request(text) or re.search(r"\b(faster|slower)\b", text_l):
                    return "I did not change the scan speed. A relative speed change needs a valid current scan-speed readback first."
                return self.missing_unit_message("scan speed", "`700 A/s` or `70 nm/s`")
            range_A = self.read_float_parameter("RangeX", fallback=700.0)
            return self.execute_chat_level1_action(
                "scan speed",
                "{} A/s".format(self.fmt6(target)),
                chat_arm,
                lambda: self.set_scan_speed(target, range_A, arm=True),
            )
        if write_kind == "rotation":
            target = self.resolve_rotation_target_deg(text)
            if target is None:
                return "I did not change scan rotation. Use an absolute angle, for example `45 deg` or `90`."
            lo, hi = self.safety_limits()["level1_rotation_deg"]
            if not (float(lo) <= target <= float(hi)):
                return "I did not change scan rotation. Level 1 allows {}..{} deg.".format(lo, hi)
            return self.execute_chat_level1_action(
                "scan rotation",
                "{} deg".format(self.fmt6(target)),
                chat_arm,
                lambda: self.set_rotation(target, arm=True),
            )
        if write_kind in ("offset_x", "offset_y"):
            axis = "x" if write_kind == "offset_x" else "y"
            target = self.resolve_offset_target_A(text, axis)
            if target is None:
                return self.missing_unit_message(
                    "Offset{}".format(axis.upper()),
                    "`100 A` or `10 nm`",
                )
            return self.execute_chat_level1_action(
                "Offset{}".format(axis.upper()),
                "{} A".format(self.fmt6(target)),
                chat_arm,
                lambda: self.set_offset_axis(axis, target, arm=True),
            )
        if write_kind in ("slope_x", "slope_y"):
            target = self.resolve_slope_target_A_per_A(text, current_refname=spec["refname"])
            if target is None:
                if self.is_relative_request(text):
                    return "I did not change {}. A relative change needs a valid current readback first.".format(
                        spec["label"]
                    )
                return self.missing_unit_message(spec["label"], "`0.01 A/A`")
            if abs(target) > self.safety_limits()["level1_max_abs_scan_slope"]:
                return "I did not change {}. Level 1 allows abs(slope) <= {}.".format(
                    spec["label"],
                    self.safety_limits()["level1_max_abs_scan_slope"],
                )
            return self.execute_chat_level1_action(
                spec["label"],
                target,
                chat_arm,
                lambda: self.set_scan_slope(
                    slope_x=target if write_kind == "slope_x" else None,
                    slope_y=target if write_kind == "slope_y" else None,
                    arm=True,
                ),
            )
        if write_kind in ("feedback_cp", "feedback_ci"):
            target = self.resolve_db_target(text, current_refname=spec["refname"])
            if target is None:
                if self.is_relative_request(text):
                    return "I did not change {}. A relative change needs a valid current readback first.".format(
                        spec["label"]
                    )
                return self.missing_unit_message(spec["label"], "`-90 dB`")
            limits = self.safety_limits()["level1_feedback_cp_ci_range_dB"]
            if not (limits[0] <= target <= limits[1]):
                return (
                    "I did not change {}. Level 1 allows {}..{} dB."
                ).format(spec["label"], limits[0], limits[1])
            other_key = "feedback_ci" if write_kind == "feedback_cp" else "feedback_cp"
            other = self.read_float_parameter(PARAM_SPECS[other_key]["refname"], fallback=-90.0)
            cp = target if write_kind == "feedback_cp" else other
            ci = target if write_kind == "feedback_ci" else other
            return self.execute_chat_level1_action(
                "feedback CP/CI",
                "CP {}, CI {}".format(self.fmt6(cp), self.fmt6(ci)),
                chat_arm,
                lambda: self.set_feedback_cp_ci(cp, ci, arm=True),
            )
        return None

    def route_absolute_offset_xy_write(self, text, chat_arm=False):
        """Route "set offset X and Y to <length>" to a combined OffsetX/Y Level-1 write.

        Args:
            text (str): user chat text.
            chat_arm (bool, optional): chat actions armed by the operator. Defaults to False.

        Returns:
            str | None: markdown reply (result or error), or None if the text is not such a request.
        """
        parsed = self.parse_absolute_offset_xy_write(text)
        if parsed is None:
            return None
        if parsed.get("error"):
            return parsed["error"]
        target_x = parsed["offset_x_A"]
        target_y = parsed["offset_y_A"]
        target = {
            "to_OffsetX_A": self.fmt6(target_x),
            "to_OffsetY_A": self.fmt6(target_y),
            "interpretation": parsed["interpretation"],
        }
        return self.execute_chat_level1_action(
            "OffsetX/Y",
            target,
            chat_arm,
            lambda target_x=target_x, target_y=target_y: self.set_offset_xy(
                target_x,
                target_y,
                arm=True,
            ),
        )

    def parse_absolute_offset_xy_write(self, text):
        """Parse a shared absolute OffsetX/Y value from text like "set offset x and y to 0 A".

        Args:
            text (str): user chat text.

        Returns:
            dict | None: None if not a shared X/Y offset write; {"error": str} if the unit is missing; otherwise
            {"offset_x_A" (float, A), "offset_y_A" (float, A), "interpretation" (str)}.
        """
        text_s = str(text)
        text_l = text_s.lower()
        if not re.search(r"\b(set|change|adjust|make|configure|apply|move)\b", text_l):
            return None
        shared_xy = bool(
            re.search(r"\boffsets?\s*(?:x\s*(?:and|&|/)\s*y|xy|x/y)\b", text_l)
            or re.search(r"\boffset\s*x\s*(?:and|&|/)\s*y\b", text_l)
            or re.search(r"\boffset\s*y\s*(?:and|&|/)\s*x\b", text_l)
        )
        if not shared_xy:
            return None
        parsed = self.parse_si_quantity(text_s, "length_A")
        if parsed is None:
            return {
                "error": self.missing_unit_message(
                    "OffsetX/Y",
                    "`0 A`, `100 A`, or `10 nm`",
                )
            }
        value_A = float(parsed["value"])
        return {
            "offset_x_A": value_A,
            "offset_y_A": value_A,
            "interpretation": "same absolute world-coordinate value for OffsetX and OffsetY",
        }

    def route_relative_offset_shift(self, text, chat_arm=False):
        """Shift the scan offset relative to the current image frame (rotation-aware) as a Level-1 action.

        Reads OffsetX/Y and Rotation, converts the local image-frame shift into world coordinates and writes the
        new OffsetX/Y.

        Args:
            text (str): user chat text, e.g. "shift image 100 A left".
            chat_arm (bool, optional): chat actions armed by the operator. Defaults to False.

        Returns:
            str | None: markdown reply (result or error), or None if the text is not a shift request.
        """
        parsed = self.parse_relative_offset_shift(text)
        if parsed is None:
            return None
        if parsed.get("error"):
            return parsed["error"]
        current_x = self.read_float_parameter("OffsetX", fallback=0.0)
        current_y = self.read_float_parameter("OffsetY", fallback=0.0)
        rotation = self.read_float_parameter("Rotation", fallback=0.0)
        local_dx = parsed["local_dx_A"]
        local_dy = parsed["local_dy_A"]
        shift = ScanGeometry(
            range_x_A=1.0,
            range_y_A=1.0,
            points_x=2,
            points_y=2,
            offset_x_A=0.0,
            offset_y_A=0.0,
            rotation_deg=rotation,
        ).local_vector_to_world(local_dx, local_dy)
        world_dx = shift.x_A
        world_dy = shift.y_A
        target_x = current_x + world_dx
        target_y = current_y + world_dy
        target = {
            "from_OffsetX_A": self.fmt6(current_x),
            "from_OffsetY_A": self.fmt6(current_y),
            "to_OffsetX_A": self.fmt6(target_x),
            "to_OffsetY_A": self.fmt6(target_y),
            "rotation_deg": self.fmt6(rotation),
            "local_dx_A": self.fmt6(local_dx),
            "local_dy_A": self.fmt6(local_dy),
            "world_dx_A": self.fmt6(world_dx),
            "world_dy_A": self.fmt6(world_dy),
        }
        return self.execute_chat_level1_action(
            "relative OffsetX/Y shift",
            target,
            chat_arm,
            lambda target_x=target_x, target_y=target_y: self.set_offset_xy(
                target_x,
                target_y,
                arm=True,
            ),
        )

    def parse_relative_offset_shift(self, text):
        """Parse a relative image shift (direction words and length) in the local scan frame.

        Args:
            text (str): user chat text, e.g. "shift scan down by 10 nm".

        Returns:
            dict | None: None if not a shift request; {"error": str} if the length unit is missing; otherwise
            {"amount_A" (float, A), "directions" (list[str]), "local_dx_A" (float, A, +right),
            "local_dy_A" (float, A, +up)}.
        """
        text_s = str(text)
        text_l = text_s.lower()
        if not re.search(r"\b(shift|move|relocate)\b", text_l):
            return None
        if not re.search(r"\b(image|scan|view|frame|feature|features|offset|landscape)\b", text_l):
            return None
        directions = {
            "left": (-1.0, 0.0),
            "right": (1.0, 0.0),
            "up": (0.0, 1.0),
            "above": (0.0, 1.0),
            "top": (0.0, 1.0),
            "down": (0.0, -1.0),
            "below": (0.0, -1.0),
            "bottom": (0.0, -1.0),
        }
        direction_hits = [
            name for name in directions if re.search(r"\b{}\b".format(name), text_l)
        ]
        if not direction_hits:
            return None

        amount = self.parse_si_quantity(text_s, "length_A")
        if amount is None:
            return {
                "error": (
                    "I did not shift OffsetX/Y. Please include an explicit "
                    "length unit, for example `shift image 100 A left` or "
                    "`shift scan down by 10 nm`."
                )
            }
        amount_A = abs(float(amount["value"]))
        local_dx = 0.0
        local_dy = 0.0
        for direction in direction_hits:
            dx, dy = directions[direction]
            local_dx += dx * amount_A
            local_dy += dy * amount_A
        return {
            "amount_A": amount_A,
            "directions": direction_hits,
            "local_dx_A": local_dx,
            "local_dy_A": local_dy,
        }

    def resolve_numeric_target(
        self,
        text,
        current_refname=None,
        percent_ok=False,
        relative_words=None,
    ):
        """Resolve a unitless numeric target from text, supporting relative and percent changes.

        Handles relative words (e.g. "faster" -> factor), "increase/decrease ... <n>" deltas, "+/- n %" and
        falls back to the last number in the text.

        Args:
            text (str): user chat text.
            current_refname (str | None, optional): gxsm parameter refname for the current value, needed for
                relative changes. Defaults to None.
            percent_ok (bool, optional): allow percent changes. Defaults to False.
            relative_words (dict[str, float] | None, optional): word -> multiplicative factor. Defaults to None.

        Returns:
            float | None: target value in the parameter's native unit, or None (e.g. relative request without a
            valid readback, or no number).
        """
        text_l = text.lower()
        current = None
        if current_refname:
            current = self.read_float_parameter(current_refname, fallback=np.nan)
            if not np.isfinite(current):
                current = None
        relative_words = relative_words or {}
        relative_requested = self.is_relative_request(text) or any(
            re.search(r"\b{}\b".format(re.escape(word)), text_l)
            for word in relative_words
        )
        if relative_requested and current is None:
            return None
        for word, factor in relative_words.items():
            if re.search(r"\b{}\b".format(re.escape(word)), text_l) and current is not None:
                percent = self.parse_percent(text_l)
                return current * (1.0 + percent / 100.0) if percent is not None else current * factor
        delta_match = re.search(
            r"\b(?:increase|raise|decrease|lower|up|down)\b[^-+\d]*([-+]?\d+(?:\.\d+)?)",
            text_l,
        )
        if delta_match and current is not None:
            delta = float(delta_match.group(1))
            if re.search(r"\b(decrease|lower|down)\b", text_l):
                delta = -abs(delta)
            elif re.search(r"\b(increase|raise|up)\b", text_l):
                delta = abs(delta)
            if percent_ok and "%" in text_l:
                return current * (1.0 + delta / 100.0)
            return current + delta
        if percent_ok and current is not None:
            percent = self.parse_percent(text_l)
            if percent is not None and re.search(r"\b(increase|raise|decrease|lower)\b", text_l):
                sign = -1.0 if re.search(r"\b(decrease|lower)\b", text_l) else 1.0
                return current * (1.0 + sign * abs(percent) / 100.0)
        return self.last_number(text)

    def si_quantity_specs(self):
        """Return the unit tables used to parse physical quantities from chat text.

        Returns:
            dict: kind -> {"base_unit" (str), "units" (dict[str, float] unit spelling -> factor to base unit)}.
            Kinds: "voltage" (V), "current" (nA), "length_A" (A), "scan_speed" (A/s), "angle" (deg), "db" (dB),
            "slope" (A/A), "points" (points).
        """
        return {
            "voltage": {
                "base_unit": "V",
                "units": {
                    "V": 1.0,
                    "v": 1.0,
                    "volt": 1.0,
                    "volts": 1.0,
                    "mV": 1e-3,
                    "mv": 1e-3,
                    "millivolt": 1e-3,
                    "millivolts": 1e-3,
                    "uV": 1e-6,
                    "uv": 1e-6,
                    "µv": 1e-6,
                    "µV": 1e-6,
                    "microvolt": 1e-6,
                    "microvolts": 1e-6,
                    "MV": 1e6,
                    "kv": 1e3,
                    "kV": 1e3,
                },
            },
            "current": {
                "base_unit": "nA",
                "units": {
                    "na": 1.0,
                    "nanoamp": 1.0,
                    "nanoamps": 1.0,
                    "nanoampere": 1.0,
                    "nanoamperes": 1.0,
                    "pa": 1e-3,
                    "picoamp": 1e-3,
                    "picoamps": 1e-3,
                    "picoampere": 1e-3,
                    "picoamperes": 1e-3,
                    "ua": 1e3,
                    "µa": 1e3,
                    "microamp": 1e3,
                    "microamps": 1e3,
                    "a": 1e9,
                    "amp": 1e9,
                    "amps": 1e9,
                },
            },
            "length_A": {
                "base_unit": "A",
                "units": {
                    "a": 1.0,
                    "å": 1.0,
                    "ang": 1.0,
                    "angstrom": 1.0,
                    "angstroms": 1.0,
                    "nm": 10.0,
                    "nanometer": 10.0,
                    "nanometers": 10.0,
                    "pm": 0.01,
                    "picometer": 0.01,
                    "picometers": 0.01,
                    "um": 1e4,
                    "µm": 1e4,
                    "micrometer": 1e4,
                    "micrometers": 1e4,
                },
            },
            "scan_speed": {
                "base_unit": "A/s",
                "units": {
                    "a/s": 1.0,
                    "å/s": 1.0,
                    "ang/s": 1.0,
                    "angstrom/s": 1.0,
                    "angstroms/s": 1.0,
                    "a/sec": 1.0,
                    "ang/sec": 1.0,
                    "angstrom/sec": 1.0,
                    "nm/s": 10.0,
                    "nm/sec": 10.0,
                    "um/s": 1e4,
                    "µm/s": 1e4,
                },
            },
            "angle": {
                "base_unit": "deg",
                "units": {
                    "deg": 1.0,
                    "degree": 1.0,
                    "degrees": 1.0,
                },
            },
            "db": {
                "base_unit": "dB",
                "units": {
                    "db": 1.0,
                },
            },
            "slope": {
                "base_unit": "A/A",
                "units": {
                    "a/a": 1.0,
                    "å/å": 1.0,
                    "ang/ang": 1.0,
                    "angstrom/angstrom": 1.0,
                },
            },
            "points": {
                "base_unit": "points",
                "units": {
                    "count": 1.0,
                    "counts": 1.0,
                    "point": 1.0,
                    "points": 1.0,
                    "px": 1.0,
                    "pixel": 1.0,
                    "pixels": 1.0,
                },
            },
        }

    def parse_si_quantity(self, text, kind):
        """Parse the last "<number> <unit>" occurrence of a quantity kind from text.

        Args:
            text (str): user text.
            kind (str): key of si_quantity_specs(), e.g. "voltage", "current", "length_A", "scan_speed".

        Returns:
            dict | None: {"value" (float, in the kind's base unit), "raw_value" (float, as typed), "unit" (str, as
            typed), "base_unit" (str), "text" (str, matched substring)}; None if no value with a known unit.

        Raises:
            KeyError: if ``kind`` is not a known quantity kind.
        """
        spec = self.si_quantity_specs()[kind]
        units = spec["units"]
        number_pattern = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?"
        unit_pattern = "|".join(
            re.escape(unit) for unit in sorted(units, key=len, reverse=True)
        )
        pattern = re.compile(
            r"({})\s*({})(?![a-zA-Z/µÅå])".format(number_pattern, unit_pattern),
            re.IGNORECASE,
        )
        matches = list(pattern.finditer(str(text)))
        if not matches:
            return None
        match = matches[-1]
        unit_text = match.group(2)
        unit_key = unit_text if unit_text in units else unit_text.lower()
        return {
            "value": float(match.group(1)) * units[unit_key],
            "raw_value": float(match.group(1)),
            "unit": unit_text,
            "base_unit": spec["base_unit"],
            "text": match.group(0),
        }

    def missing_unit_message(self, label, expected):
        """Build the standard "no change, unit required" chat reply.

        Args:
            label (str): parameter label, e.g. "bias".
            expected (str): markdown example(s) of valid input, e.g. "`0.234 V` or `200 mV`".

        Returns:
            str: refusal message.
        """
        return (
            "I did not change {}. Please include an explicit unit, for example {}."
        ).format(label, expected)

    def voltage_unit_scale(self, unit):
        """Return the factor converting a voltage unit spelling to V.

        Args:
            unit (str | None): unit text such as "V", "mV", "uV", "kV", "MV" (case-sensitive for MV vs mV).
                None means V.

        Returns:
            float: multiplier to volts (1.0 for unknown spellings).
        """
        unit_text = str(unit or "V")
        unit_l = unit_text.lower()
        if unit_text == "MV":
            return 1e6
        if unit_text in ("mV",) or unit_l in ("mv", "millivolt", "millivolts"):
            return 0.001
        if unit_text in ("uV", "µV") or unit_l in ("uv", "µv", "microvolt", "microvolts"):
            return 1e-6
        if unit_text == "kV" or unit_l == "kv":
            return 1e3
        return 1.0

    def parse_last_voltage_literal_V(self, text):
        """Parse the last voltage literal with unit from text.

        Args:
            text (str): user text.

        Returns:
            float | None: voltage in V, or None if none found.
        """
        parsed = self.parse_si_quantity(text, "voltage")
        return None if parsed is None else parsed["value"]

    def resolve_voltage_target_V(self, text, current_refname=None, percent_ok=False):
        """Resolve an absolute or relative bias target in volts from chat text.

        Supports "increase/decrease ... <n> <unit>" deltas, "+/- n %" (if ``percent_ok``) and absolute literals.

        Args:
            text (str): user text.
            current_refname (str | None, optional): gxsm refname of the current bias, needed for relative changes.
                Defaults to None.
            percent_ok (bool, optional): allow percent changes. Defaults to False.

        Returns:
            float | None: target bias in V, or None (missing unit, or relative request without valid readback).
        """
        text_l = str(text).lower()
        current = None
        if current_refname:
            current = self.read_float_parameter(current_refname, fallback=np.nan)
            if not np.isfinite(current):
                current = None
        relative_requested = self.is_relative_request(text)
        if relative_requested and current is None:
            return None

        delta_match = re.search(
            r"\b(?:increase|raise|decrease|lower|up|down)\b[^-+\d]*"
            r"([-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)\s*"
            r"(MV|mV|uV|µV|kV|mv|millivolts?|v|volts?)\b",
            str(text),
            re.IGNORECASE,
        )
        if delta_match and current is not None:
            delta = float(delta_match.group(1)) * self.voltage_unit_scale(delta_match.group(2))
            if re.search(r"\b(decrease|lower|down)\b", text_l):
                delta = -abs(delta)
            elif re.search(r"\b(increase|raise|up)\b", text_l):
                delta = abs(delta)
            if percent_ok and "%" in text_l:
                return current * (1.0 + delta / 100.0)
            return current + delta

        if percent_ok and current is not None:
            percent = self.parse_percent(text_l)
            if percent is not None and re.search(r"\b(increase|raise|decrease|lower)\b", text_l):
                sign = -1.0 if re.search(r"\b(decrease|lower)\b", text_l) else 1.0
                return current * (1.0 + sign * abs(percent) / 100.0)

        return self.parse_last_voltage_literal_V(text)

    def resolve_quantity_target(self, text, kind, current_refname=None, percent_ok=False, relative_words=None):
        """Resolve an absolute or relative target for a unit-bearing quantity from chat text.

        Args:
            text (str): user text.
            kind (str): si_quantity_specs() kind, e.g. "scan_speed", "slope", "db".
            current_refname (str | None, optional): gxsm refname of the current value for relative changes.
                Defaults to None.
            percent_ok (bool, optional): allow percent changes. Defaults to False.
            relative_words (dict[str, float] | None, optional): word -> multiplicative factor (e.g.
                {"faster": 1.2}). Defaults to None.

        Returns:
            float | None: target in the kind's base unit, or None if not resolvable.
        """
        text_l = str(text).lower()
        current = None
        if current_refname:
            current = self.read_float_parameter(current_refname, fallback=np.nan)
            if not np.isfinite(current):
                current = None
        relative_words = relative_words or {}
        relative_requested = self.is_relative_request(text) or any(
            re.search(r"\b{}\b".format(re.escape(word)), text_l)
            for word in relative_words
        )
        if relative_requested and current is None:
            return None
        for word, factor in relative_words.items():
            if re.search(r"\b{}\b".format(re.escape(word)), text_l) and current is not None:
                percent = self.parse_percent(text_l)
                return current * (1.0 + percent / 100.0) if percent is not None else current * factor
        if re.search(r"\b(?:increase|raise|decrease|lower|up|down)\b", text_l) and current is not None:
            parsed = self.parse_si_quantity(text, kind)
            if parsed is None:
                return None
            delta = parsed["value"]
            if re.search(r"\b(decrease|lower|down)\b", text_l):
                delta = -abs(delta)
            elif re.search(r"\b(increase|raise|up)\b", text_l):
                delta = abs(delta)
            if percent_ok and "%" in text_l:
                return current * (1.0 + delta / 100.0)
            return current + delta
        if percent_ok and current is not None:
            percent = self.parse_percent(text_l)
            if percent is not None and re.search(r"\b(increase|raise|decrease|lower)\b", text_l):
                sign = -1.0 if re.search(r"\b(decrease|lower)\b", text_l) else 1.0
                return current * (1.0 + sign * abs(percent) / 100.0)
        parsed = self.parse_si_quantity(text, kind)
        return None if parsed is None else parsed["value"]

    def resolve_scan_speed_target_A_s(self, text, current_refname=None, percent_ok=False, relative_words=None):
        """Resolve a scan speed target from chat text (see resolve_quantity_target).

        Args:
            text (str): user text, e.g. "scan speed 700 A/s" or "scan faster".
            current_refname (str | None, optional): refname of the current scan speed. Defaults to None.
            percent_ok (bool, optional): allow percent changes. Defaults to False.
            relative_words (dict[str, float] | None, optional): word -> factor. Defaults to None.

        Returns:
            float | None: scan speed in A/s, or None.
        """
        return self.resolve_quantity_target(
            text,
            "scan_speed",
            current_refname=current_refname,
            percent_ok=percent_ok,
            relative_words=relative_words,
        )

    def resolve_rotation_target_deg(self, text):
        """Resolve an absolute scan rotation from chat text.

        Uses an angle with unit if present, otherwise the last number when a rotation/angle word is present.

        Args:
            text (str): user text.

        Returns:
            float | None: rotation in deg, or None.
        """
        parsed = self.parse_si_quantity(text, "angle")
        if parsed is not None:
            return parsed["value"]
        text_l = str(text).lower()
        if not re.search(r"\b(rotation|scan rotation|rotate|scan angle|angle)\b", text_l):
            return None
        matches = re.findall(
            r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?",
            str(text),
        )
        return None if not matches else float(matches[-1])

    def resolve_offset_target_A(self, text, axis):
        """Resolve an absolute OffsetX or OffsetY target with explicit length unit from chat text.

        Args:
            text (str): user text, e.g. "set offset x to 100 A".
            axis (str): "x" or "y".

        Returns:
            float | None: offset in A (world coordinates), or None if the axis/value/unit is missing.
        """
        axis = str(axis).lower()
        if axis not in ("x", "y"):
            return None
        text_s = str(text)
        text_l = text_s.lower()
        if not re.search(
            r"\b(?:offset\s*{}|offset{}|scan offset\s*{}|world offset\s*{})\b".format(
                axis,
                axis,
                axis,
                axis,
            ),
            text_l,
        ):
            return None

        spec = self.si_quantity_specs()["length_A"]
        units = spec["units"]
        number_pattern = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?"
        unit_pattern = "|".join(
            re.escape(unit) for unit in sorted(units, key=len, reverse=True)
        )
        axis_pattern = re.compile(
            r"(?:offset\s*{}|offset{}|scan offset\s*{}|world offset\s*{})"
            r"[^-+0-9eE]*({})\s*({})(?![a-zA-Z/µÅå])".format(
                axis,
                axis,
                axis,
                axis,
                number_pattern,
                unit_pattern,
            ),
            re.IGNORECASE,
        )
        matches = list(axis_pattern.finditer(text_s))
        if not matches:
            return None
        match = matches[-1]
        unit_text = match.group(2)
        unit_key = unit_text if unit_text in units else unit_text.lower()
        return float(match.group(1)) * units[unit_key]

    def resolve_slope_target_A_per_A(self, text, current_refname=None):
        """Resolve a scan slope target (A/A) from chat text.

        Args:
            text (str): user text.
            current_refname (str | None, optional): refname of the current slope for relative changes.
                Defaults to None.

        Returns:
            float | None: slope in A/A, or None.
        """
        return self.resolve_quantity_target(text, "slope", current_refname=current_refname)

    def resolve_db_target(self, text, current_refname=None):
        """Resolve a feedback CP/CI target in dB from chat text.

        Args:
            text (str): user text.
            current_refname (str | None, optional): refname of the current CP/CI value for relative changes.
                Defaults to None.

        Returns:
            float | None: target in dB, or None.
        """
        return self.resolve_quantity_target(text, "db", current_refname=current_refname)

    def is_relative_request(self, text):
        """Heuristic: does the text request a relative change (increase/decrease/more/less or %)?

        Args:
            text (str): user text.

        Returns:
            bool: True for a relative request.
        """
        return bool(
            re.search(
                r"\b(increase|raise|decrease|lower|up|down|more|less)\b",
                str(text).lower(),
            )
            or "%" in str(text)
        )

    def resolve_current_target_nA(self, text, current_refname):
        """Resolve a tunneling current setpoint target from chat text.

        Args:
            text (str): user text, e.g. "current setpoint 10 pA" or "increase current by 20 %".
            current_refname (str): gxsm refname of the current setpoint (used for relative changes).

        Returns:
            float | None: setpoint in nA, or None if no unit-bearing value could be resolved.
        """
        text_l = text.lower()
        if re.search(r"\b(increase|raise|decrease|lower|up|down)\b", text_l) or "%" in text_l:
            return self.resolve_numeric_target(
                text,
                current_refname=current_refname,
                percent_ok=True,
            )
        parsed = self.parse_current_request(text)
        if parsed is not None:
            value, unit = parsed
            return float(value) / 1000.0 if str(unit).lower() == "pa" else float(value)
        return None

    def parse_percent(self, text_l):
        """Parse the first "<number> %" from text.

        Args:
            text_l (str): lower-cased user text.

        Returns:
            float | None: percent value (e.g. 20.0 for "20 %"), or None.
        """
        match = re.search(r"([-+]?\d+(?:\.\d+)?)\s*%", text_l)
        return None if not match else float(match.group(1))

    def format_live_monitor_readback(self):
        """Read the fast XYZ and RPSPMC monitors and format them as a chat reply.

        Returns:
            str: markdown with compact values (xyz_monitor_V, bias_V, current_nA, gvp_u_V, pac_ampl_mV,
            pac_dfreq_Hz) plus a full JSON block, or an error message with traceback.
        """
        try:
            xyz = self.runner.read_xyz_monitor()
            rpspmc = self.runner.read_rpspmc_monitor()
            self.chat_context["last_action_domain"] = "monitor"
            compact = {
                "xyz_monitor_V": xyz.get("monitor"),
                "bias_V": rpspmc.get("bias"),
                "current_nA": rpspmc.get("current"),
                "gvp_u_V": (rpspmc.get("gvp") or {}).get("u"),
                "pac_ampl_mV": (rpspmc.get("pac") or {}).get("ampl"),
                "pac_dfreq_Hz": (rpspmc.get("pac") or {}).get("dfreq"),
            }
            compact = self.jsonable(compact)
            lines = ["Fast live monitor readback:"]
            for label, value in compact.items():
                lines.append("{}: {}".format(label, value))
            return "\n".join(lines) + "\n\n```json\n{}\n```".format(
                json.dumps(self.jsonable({"compact": compact, "xyz": xyz, "rpspmc": rpspmc}), indent=2)
            )
        except Exception as exc:
            return (
                "Fast monitor readback failed: {}\n\n```text\n{}\n```"
            ).format(str(exc), traceback.format_exc())

    def try_chat_scan_analysis(self, text):
        """Run a deterministic tip/scan analysis on the current scan when the text asks for it.

        Args:
            text (str): user text; may contain "channel N" and "<N> lines" (default channel 0, 256 lines).

        Returns:
            str | None: markdown analysis reply or error; a dry-run notice when not live; None if the text is not
            an analysis request.
        """
        if not self.live:
            return "Tip/scan analysis needs live GXSM scan data. The GUI is currently in dry-run mode."
        text_l = text.lower()
        wants_tip = any(
            phrase in text_l
            for phrase in (
                "tip shape",
                "tip quality",
                "tip assessment",
                "tip analysis",
                "double tip",
                "multi tip",
                "multiple tip",
                "autocorrelation",
            )
        )
        wants_scan_analysis = (
            "scan" in text_l
            and any(word in text_l for word in ("analyze", "analyse", "analysis", "assess", "evaluate", "check"))
        )
        if not (wants_tip or wants_scan_analysis):
            return None
        channel = self.parse_channel_request(text, default=0)
        lines = self.parse_line_count_request(text, default=256)
        prefix = "chat_tip_analysis_{}".format(time.strftime("%Y%m%d-%H%M%S"))
        try:
            _fig, report, report_path = self.analyze_current_scan(
                channel=channel,
                chunk_lines=lines,
                output_prefix=prefix,
            )
            if isinstance(report, dict) and report.get("error"):
                return (
                    "Tip/scan analysis failed:\n\n```json\n{}\n```"
                ).format(json.dumps(report, indent=2))
            return self.format_tip_analysis_reply(report, report_path)
        except Exception as exc:
            return (
                "Tip/scan analysis failed: {}\n\n```text\n{}\n```"
            ).format(str(exc), traceback.format_exc())

    def format_tip_analysis_reply(self, report, report_path):
        """Format a tip/scan analysis report as a chat reply.

        Args:
            report (dict): analysis report with "tip_quality" (verdict, confidence, flattened_stats.roughness_std
                in A, autocorrelation_secondary_peaks) and "landscape" (hazards, flat_candidates, best_candidate
                with px/py and world_x_A/world_y_A).
            report_path (str | None): path of the saved full JSON report.

        Returns:
            str: markdown summary plus compact JSON block.
        """
        quality = report.get("tip_quality", {}) if isinstance(report, dict) else {}
        landscape = report.get("landscape", {}) if isinstance(report, dict) else {}
        peaks = [
            peak for peak in quality.get("autocorrelation_secondary_peaks", [])
            if peak.get("used_for_tip_verdict")
        ]
        hazards = landscape.get("hazards", [])
        candidates = landscape.get("flat_candidates", [])
        best = landscape.get("best_candidate") or {}
        lines = [
            "Deterministic tip/scan analysis complete.",
            "Tip verdict: {} (confidence: {}).".format(
                quality.get("verdict", "n/a"),
                quality.get("confidence", "n/a"),
            ),
        ]
        rough = quality.get("flattened_stats", {}).get("roughness_std")
        if rough is not None:
            lines.append("Flattened roughness std: {:.6g} A.".format(float(rough)))
        if peaks:
            lines.append("Autocorrelation peaks used for verdict:")
            for peak in peaks[:4]:
                lines.append(
                    "- corr={:.4g}, distance~{:.3g} A, angle={:.3g} deg, dx={}, dy={}".format(
                        float(peak.get("corr", 0.0)),
                        float(peak.get("dist_A_approx", 0.0)),
                        float(peak.get("angle_deg", 0.0)),
                        peak.get("dx"),
                        peak.get("dy"),
                    )
                )
        else:
            lines.append("No strong autocorrelation secondary peak was selected for the tip verdict.")
        if hazards is not None:
            lines.append("Detected major hazards/bumps: {}.".format(len(hazards)))
        if candidates is not None:
            lines.append("Flat work-area candidates: {}.".format(len(candidates)))
        if best:
            lines.append(
                "Best flat candidate: px={}, py={}, world=({}, {}) A.".format(
                    best.get("px"),
                    best.get("py"),
                    best.get("world_x_A"),
                    best.get("world_y_A"),
                )
            )
        if report_path:
            lines.append("Full JSON report: {}".format(report_path))
        compact = {
            "tip_quality": quality,
            "landscape_summary": {
                "hazard_count": len(hazards or []),
                "flat_candidate_count": len(candidates or []),
                "best_candidate": best,
            },
            "report_path": report_path,
        }
        return "\n".join(lines) + "\n\n```json\n{}\n```".format(
            json.dumps(self.jsonable(compact), indent=2)
        )

    def parse_channel_request(self, text, default=0):
        """Parse "ch N" / "channel N" from text.

        Args:
            text (str): user text.
            default (int, optional): channel when none is given. Defaults to 0.

        Returns:
            int: scan channel index.
        """
        match = re.search(r"\bch(?:annel)?\s*=?\s*(\d+)\b", text, re.IGNORECASE)
        return int(match.group(1)) if match else int(default)

    def parse_line_count_request(self, text, default=256):
        """Parse "<N> lines" from text, clamped to gui "live_readouts.line_count_range".

        Args:
            text (str): user text.
            default (int, optional): line count when none is given. Defaults to 256.

        Returns:
            int: number of scan lines.
        """
        match = re.search(r"(\d+)\s*(?:lines?|scan lines?)\b", text, re.IGNORECASE)
        if not match:
            return int(default)
        lo, hi = self.gui_default("live_readouts.line_count_range", [8, 2048])
        return max(int(lo), min(int(hi), int(match.group(1))))

    def try_chat_parameter_read(self, text):
        """Legacy fallback: read parameters named in a read-style chat message.

        Args:
            text (str): user text.

        Returns:
            str | None: markdown readback, or None if no read verb or known parameter alias was found.
        """
        if not re.search(
            r"\b(read|show|get|report|status|settings|what('?s| is)?|current)\b",
            text,
            re.IGNORECASE,
        ):
            return None
        text_l = text.lower()
        read_all = bool(
            re.search(r"\b(all|status|settings|parameters|everything)\b", text_l)
        )
        matches = []
        for alias, label, refname in PARAM_ALIASES:
            if alias in text_l and refname:
                matches.append((label, refname))
        if "scan" in text_l and any(
            word in text_l for word in ("geometry", "size", "range", "points", "steps")
        ):
            read_all = True
        if read_all:
            matches = list(KNOWN_READBACK_REFS)
        if not matches:
            return None
        return self.format_parameter_readback(matches)

    def try_chat_scan_action(self, text, chat_arm=False):
        """Legacy fallback: route "start/stop scan" chat text to a Level-1 action.

        Args:
            text (str): user text.
            chat_arm (bool, optional): chat actions armed by the operator. Defaults to False.

        Returns:
            str | None: markdown reply, or None if not a scan start/stop request.
        """
        text_l = text.lower()
        if "scan" not in text_l:
            return None
        if re.search(r"\b(start|begin|run)\b", text_l):
            return self.execute_chat_level1_action(
                "start scan",
                "startscan",
                chat_arm,
                lambda: self.start_scan(arm=True),
            )
        if re.search(r"\b(stop|halt|abort|end)\b", text_l):
            return self.execute_chat_level1_action(
                "stop scan",
                "stopscan",
                chat_arm,
                lambda: self.stop_scan(arm=True),
            )
        return None

    def format_parameter_readback(self, items):
        """Read gxsm parameters and format them as a chat reply; updates the chat context.

        Adds informational pixel spacings steps_x/y_A_informative = Range/(Points-1) in A.

        Args:
            items (Iterable[tuple[str, str]]): (label, gxsm refname) pairs; duplicate labels are skipped.

        Returns:
            str: markdown list of values plus JSON {"values", "records"}, or an error message with traceback.
        """
        seen = set()
        result = {}
        records = {}
        try:
            for label, refname in items:
                if label in seen:
                    continue
                seen.add(label)
                rec = self.runner.get_parameter(refname)
                result[label] = rec.result_summary
                records[label] = self.jsonable(rec.__dict__)
            self.add_scan_spacing(result)
            self.chat_context["last_readback"] = dict(result)
            if len(seen) == 1:
                label = next(iter(seen))
                for key, spec in PARAM_SPECS.items():
                    if spec["label"] == label:
                        self.chat_context["last_parameter"] = key
                        break
            lines = []
            for label in sorted(result):
                lines.append("{}: {}".format(label, result[label]))
            return (
                "Current GXSM readback:\n\n"
                + "\n".join(lines)
                + "\n\nScan StepsX/Y are informational pixel spacings computed "
                "as Range/(Points-1), in Angstrom.\n\n```json\n{}\n```"
            ).format(json.dumps({"values": result, "records": records}, indent=2))
        except Exception as exc:
            return (
                "Parameter readback failed: {}\n\n```text\n{}\n```"
            ).format(str(exc), traceback.format_exc())

    def add_scan_spacing(self, values):
        """Add informational pixel spacings to a readback dict in place.

        Args:
            values (dict): readback values; uses "range_x_A"/"range_y_A" (A) and "points_x"/"points_y" (int) and
                adds "steps_x_A_informative"/"steps_y_A_informative" (A). Errors are ignored.

        Returns:
            None.
        """
        try:
            rx = values.get("range_x_A")
            ry = values.get("range_y_A")
            px = values.get("points_x")
            py = values.get("points_y")
            if rx is not None and px is not None and float(px) > 1:
                values["steps_x_A_informative"] = float(rx) / (float(px) - 1.0)
            if ry is not None and py is not None and float(py) > 1:
                values["steps_y_A_informative"] = float(ry) / (float(py) - 1.0)
        except Exception:
            pass

    def try_chat_parameter_write(self, text, chat_arm=False):
        """Legacy fallback: parse keyword-based parameter writes (bias, current setpoint, scan speed, geometry,
        offsets, slopes, CP/CI) and run them as Level-1 chat actions.

        Args:
            text (str): user text with a set/change verb.
            chat_arm (bool, optional): chat actions armed by the operator. Defaults to False.

        Returns:
            str | None: markdown reply (result or refusal), or None if nothing matched.
        """
        if not re.search(r"\b(set|change|adjust|make|configure|apply|rotate|move)\b", text, re.IGNORECASE):
            return None
        text_l = text.lower()
        if "bias" in text_l:
            target = self.resolve_voltage_target_V(
                text,
                current_refname="dsp-fbs-bias",
                percent_ok=True,
            )
            if target is None:
                return self.missing_unit_message("bias", "`0.234 V` or `200 mV`")
            if abs(target) > self.safety_limits()["level1_max_abs_bias_V"]:
                return (
                    "I did not change the bias. A target of {:.3g} V is outside "
                    "the Level 1 automatic limit of +/-1 V."
                ).format(target)
            return self.execute_chat_level1_action(
                "bias",
                target,
                chat_arm,
                lambda: self.set_bias(target, arm=True),
            )
        if "current" in text_l and ("setpoint" in text_l or "set point" in text_l):
            parsed = self.parse_current_request(text)
            if parsed is None:
                return self.missing_unit_message("current setpoint", "`10 pA` or `0.01 nA`")
            value, unit = parsed
            current_nA = float(value)
            if current_nA > self.safety_limits()["level1_max_current_nA"]:
                return (
                    "I did not change the current setpoint. The requested value "
                    "is {:.6g} nA, above the Level 1 automatic limit of {:.6g} nA."
                ).format(current_nA, self.safety_limits()["level1_max_current_nA"])
            return self.execute_chat_level1_action(
                "current setpoint",
                "{} nA".format(current_nA),
                chat_arm,
                lambda: self.set_current(current_nA, "nA", arm=True),
            )
        if "scan speed" in text_l:
            target = self.resolve_scan_speed_target_A_s(text, current_refname="dsp-fbs-scan-speed-scan")
            if target is None:
                return self.missing_unit_message("scan speed", "`700 A/s` or `70 nm/s`")
            range_A = self.read_float_parameter("RangeX", fallback=700.0)
            return self.execute_chat_level1_action(
                "scan speed",
                "{} A/s".format(target),
                chat_arm,
                lambda: self.set_scan_speed(target, range_A, arm=True),
            )
        if any(word in text_l for word in ("scan size", "scan range", "scan geometry", "points")):
            parsed = self.parse_scan_geometry_request(text)
            if parsed is None:
                return (
                    "I did not change scan geometry. Include explicit units, "
                    "for example `700 A`, `400 points`, or `70 nm 400 px`."
                )
            range_A, points = parsed
            return self.execute_chat_level1_action(
                "scan geometry",
                "{} A, {} points".format(range_A, points),
                chat_arm,
                lambda: self.set_scan_geometry(range_A, points, arm=True),
            )
        if re.search(r"\boffset\s*x\b|\boffsetx\b|\bscan offset x\b|\bworld offset x\b", text_l):
            target = self.resolve_offset_target_A(text, "x")
            if target is None:
                return self.missing_unit_message("OffsetX", "`100 A` or `10 nm`")
            return self.execute_chat_level1_action(
                "OffsetX",
                "{} A".format(self.fmt6(target)),
                chat_arm,
                lambda: self.set_offset_axis("x", target, arm=True),
            )
        if re.search(r"\boffset\s*y\b|\boffsety\b|\bscan offset y\b|\bworld offset y\b", text_l):
            target = self.resolve_offset_target_A(text, "y")
            if target is None:
                return self.missing_unit_message("OffsetY", "`100 A` or `10 nm`")
            return self.execute_chat_level1_action(
                "OffsetY",
                "{} A".format(self.fmt6(target)),
                chat_arm,
                lambda: self.set_offset_axis("y", target, arm=True),
            )
        if "slope x" in text_l or "scan slope x" in text_l:
            target = self.resolve_slope_target_A_per_A(text, current_refname="dsp-adv-scan-slope-x")
            if target is None:
                return self.missing_unit_message("scan slope x", "`0.01 A/A`")
            if abs(target) > self.safety_limits()["level1_max_abs_scan_slope"]:
                return "I did not change scan slope x. Level 1 allows abs(slope) <= {}.".format(
                    self.safety_limits()["level1_max_abs_scan_slope"]
                )
            return self.execute_chat_level1_action(
                "scan slope x",
                target,
                chat_arm,
                lambda: self.set_scan_slope(slope_x=target, arm=True),
            )
        if "slope y" in text_l or "scan slope y" in text_l:
            target = self.resolve_slope_target_A_per_A(text, current_refname="dsp-adv-scan-slope-y")
            if target is None:
                return self.missing_unit_message("scan slope y", "`0.01 A/A`")
            if abs(target) > self.safety_limits()["level1_max_abs_scan_slope"]:
                return "I did not change scan slope y. Level 1 allows abs(slope) <= {}.".format(
                    self.safety_limits()["level1_max_abs_scan_slope"]
                )
            return self.execute_chat_level1_action(
                "scan slope y",
                target,
                chat_arm,
                lambda: self.set_scan_slope(slope_y=target, arm=True),
            )
        if re.search(r"\bcp\b", text_l) and re.search(r"\bci\b", text_l):
            cp = self.resolve_db_target(text_l.split("ci", 1)[0], current_refname="dsp-fbs-cp")
            ci = self.resolve_db_target(text_l.split("ci", 1)[1], current_refname="dsp-fbs-ci")
            if cp is None or ci is None:
                return self.missing_unit_message("feedback CP/CI", "`CP -90 dB CI -90 dB`")
            return self.execute_chat_level1_action(
                "feedback CP/CI",
                "CP {}, CI {}".format(cp, ci),
                chat_arm,
                lambda: self.set_feedback_cp_ci(cp, ci, arm=True),
            )
        return None

    def execute_chat_level1_action(self, action_name, target, chat_arm, callback):
        """Run one Level-1 chat action after the control-level and chat-arm gates.

        Args:
            action_name (str): action label, e.g. "bias", "start scan", "load tip pulse GVP".
            target (Any): human-readable target (str, float or dict) shown in the reply.
            chat_arm (bool): chat actions armed by the operator.
            callback (Callable[[], Any]): performs the action; a dict result with "error" is reported as failure.

        Returns:
            str: markdown reply with the JSON result, or a refusal if the gates are not satisfied.
        """
        is_scan_action = action_name in ("start scan", "stop scan", "restart scan")
        is_load_action = str(action_name).startswith("load ")
        blocked_phrase = (
            "I did not execute {}".format(action_name)
            if is_scan_action or is_load_action
            else "I did not change {}".format(action_name)
        )
        action_display = str(action_name)
        action_display = action_display[:1].upper() + action_display[1:]
        success_prefix = (
            "{} executed".format(action_display)
            if is_scan_action
            else "{} executed".format(action_display)
            if is_load_action
            else "{} change executed".format(action_display)
        )
        if self.control_level < 1:
            return (
                "{}. Chat Level 1 actions require Control "
                "Level 1 or higher, plus the chat arm checkbox."
            ).format(blocked_phrase)
        if not chat_arm:
            return (
                "{}. To allow this Level 1 chat action, check "
                "'Arm Level 1 chat actions' in the Chat tab and submit the "
                "request again."
            ).format(blocked_phrase)
        result = callback()
        if isinstance(result, dict) and result.get("error"):
            return (
                "I tried to execute {} ({}) but GXSM returned an error:\n\n"
                "```json\n{}\n```"
            ).format(action_name, target, json.dumps(result, indent=2))
        return (
            "{} through the Level 1 chat action gate: {}.\n\n"
            "```json\n{}\n```"
        ).format(success_prefix, target, json.dumps(result, indent=2))

    def execute_chat_level1_plan(self, plan, chat_arm=False):
        """Run a multi-step Level-1 chat plan in order; stop at the first error/blocked/cancelled step.

        Args:
            plan (list[dict]): steps with "action_name" (str), "target" (str | float | dict) and "callback"
                (Callable[[], Any]).
            chat_arm (bool, optional): chat actions armed by the operator. Defaults to False.

        Returns:
            str: markdown reply with JSON {"steps": [{index, action_name, target, result}, ...]} or a refusal.
        """
        names = [step["action_name"] for step in plan]
        if self.control_level < 1:
            return (
                "I did not execute the requested action plan ({}). Chat Level 1 "
                "actions require Control Level 1 or higher, plus the chat arm checkbox."
            ).format(" -> ".join(names))
        if not chat_arm:
            return (
                "I did not execute the requested action plan ({}). To allow this "
                "Level 1 chat action, check 'Arm Level 1 chat actions' in the "
                "Chat tab and submit the request again."
            ).format(" -> ".join(names))
        results = []
        for index, step in enumerate(plan, start=1):
            action_name = step["action_name"]
            target = step["target"]
            result = step["callback"]()
            entry = {
                "index": index,
                "action_name": action_name,
                "target": target,
                "result": result,
            }
            results.append(entry)
            if isinstance(result, dict) and (result.get("error") or result.get("blocked") or result.get("cancelled")):
                return (
                    "I stopped the Level 1 action plan at step {} ({}). "
                    "No later steps were executed.\n\n```json\n{}\n```"
                ).format(index, action_name, json.dumps(self.jsonable({"steps": results}), indent=2))
        return (
            "Level 1 action plan executed through the chat gate: {}.\n\n"
            "```json\n{}\n```"
        ).format(
            " -> ".join(names),
            json.dumps(self.jsonable({"steps": results}), indent=2),
        )

    def last_number(self, text):
        """Return the last plain number in the text.

        Args:
            text (str): any text.

        Returns:
            float | None: last number, or None if there is none.
        """
        nums = re.findall(r"[-+]?\d+(?:\.\d+)?", str(text))
        return None if not nums else float(nums[-1])

    def parse_current_request(self, text):
        """Parse a current value with unit (pA/nA/...) from text.

        Args:
            text (str): user text, e.g. "10 pA".

        Returns:
            tuple[float, str] | None: (value in nA, "nA"), or None if no current with unit is found.
        """
        parsed = self.parse_si_quantity(text, "current")
        if parsed is None:
            return None
        return parsed["value"], "nA"

    def parse_scan_points_request(self, text):
        """Parse a scan point count ("400 points", "px 256") from text.

        Args:
            text (str): user text.

        Returns:
            int | None: number of points per line, or None.
        """
        parsed = self.parse_si_quantity(text, "points")
        if parsed is not None:
            return int(round(parsed["value"]))
        text_l = str(text).lower()
        if not re.search(r"\b(points?|px|pixels?|counts?)\b", text_l):
            return None
        match = re.search(
            r"(?:points?|px|pixels?|counts?)\D*(\d+)\b",
            text_l,
        )
        if not match:
            match = re.search(
                r"\b(\d+)\D*(?:points?|px|pixels?|counts?)\b",
                text_l,
            )
        return None if not match else int(match.group(1))

    def parse_scan_geometry_request(self, text):
        """Parse scan range and point count from text; missing parts fall back to live RangeX/PointsX.

        Args:
            text (str): user text, e.g. "70 nm 400 px".

        Returns:
            tuple[float, int] | None: (range_A in A, points), or None if neither a length nor points was given.
        """
        text_l = text.lower()
        range_parsed = self.parse_si_quantity(text_l, "length_A")
        points_value = self.parse_scan_points_request(text_l)
        if range_parsed is None and points_value is None:
            return None
        range_A = (
            float(range_parsed["value"])
            if range_parsed is not None
            else self.read_float_parameter("RangeX", fallback=700.0)
        )
        points = (
            int(points_value)
            if points_value is not None
            else int(self.read_float_parameter("PointsX", fallback=400))
        )
        return range_A, points

    def read_float_parameter(self, refname, fallback):
        """Read a gxsm parameter as float, returning a fallback on any failure.

        Args:
            refname (str): gxsm parameter refname, e.g. "RangeX", "OffsetX", "dsp-fbs-bias".
            fallback (float): value returned if the read fails or yields None.

        Returns:
            float: parameter value in its gxsm unit (A, V, nA, ...) or ``fallback``.
        """
        try:
            rec = self.runner.get_parameter(refname)
            if rec.result_summary is None:
                return float(fallback)
            return float(rec.result_summary)
        except Exception:
            return float(fallback)

    def set_control_level(self, choice):
        """Gradio handler: set the GUI control level from the dropdown choice (clamped to 0..3).

        Args:
            choice (str): dropdown text such as "Level 1: ..."; unparseable input means level 0.

        Returns:
            tuple: (str: status line, dict: {"control_level" (int), "description" (str), "help" (str)}).
        """
        text = str(choice)
        try:
            level = int(text.split(":", 1)[0].replace("Level", "").strip())
        except Exception:
            level = 0
        self.control_level = max(0, min(3, level))
        return self.status_text(), {
            "control_level": self.control_level,
            "description": CONTROL_LEVELS[self.control_level],
            "help": CONTROL_LEVEL_HELP.strip(),
        }

    def microscope_operation_status(self):
        """Report the GUI-side microscope operation gate state (not gxsm scan/GVP status).

        Returns:
            dict: "status" ("busy" | "idle"), "current_operation" (dict | None), "depth" (int), "age_s"
            (float | None, s), "stale_after_s" (float, s), "note" (str).
        """
        with self.microscope_operation_lock:
            owner = dict(self.microscope_operation_owner or {})
            depth = int(self.microscope_operation_depth or 0)
        age_s = None
        if owner.get("started_monotonic") is not None:
            try:
                age_s = time.monotonic() - float(owner.get("started_monotonic"))
            except Exception:
                age_s = None
        return self.jsonable(
            {
                "status": "busy" if owner else "idle",
                "current_operation": owner or None,
                "depth": depth,
                "age_s": age_s,
                "stale_after_s": self.microscope_operation_stale_s,
                "note": (
                    "This is GUI-side coordination state only. It does not "
                    "indicate GXSM scan/GVP status."
                ),
            }
        )

    def clear_microscope_operation_gate(self):
        """Force-clear the GUI operation gate (no gxsm command is sent).

        Returns:
            dict: "cleared" (bool), "before" (dict), "after" (dict) gate status, "note" (str).
        """
        before = self.microscope_operation_status()
        with self.microscope_operation_lock:
            self.microscope_operation_owner = None
            self.microscope_operation_depth = 0
        after = self.microscope_operation_status()
        return {
            "cleared": True,
            "before": before,
            "after": after,
            "note": (
                "Cleared GUI busy flag only. No GXSM command was sent and no "
                "scan/GVP state was changed."
            ),
        }

    def require_control_level(self, required, action_name):
        """Check that the GUI control level is at least ``required``.

        Args:
            required (int): minimum control level (0..3).
            action_name (str): action name for the blocked report.

        Returns:
            dict | None: None if allowed, else {"blocked" (str), "required_level" (int), "current_level" (int),
            "reason" (str)}.
        """
        if self.control_level < required:
            return {
                "blocked": action_name,
                "required_level": required,
                "current_level": self.control_level,
                "reason": "Increase GUI control level before running this live-changing action.",
            }
        return None

    def require_arm(self, arm, action_name):
        """Check that the action's arm checkbox is set.

        Args:
            arm (bool): arm checkbox value.
            action_name (str): action description for the message ("Check the arm box to <action_name>.").

        Returns:
            dict | None: None if armed, else {"cancelled": str}.
        """
        if not arm:
            return {"cancelled": "Check the arm box to {}.".format(action_name)}
        return None

    def safety_limits(self):
        """Return the controller safety limits, mapping legacy top-level config keys.

        Legacy keys max_bias_auto_V, max_current_auto_nA, max_scan_slope_abs fill level1_max_abs_bias_V,
        level1_max_current_nA, level1_max_abs_scan_slope when not set.

        Returns:
            dict: limits such as "level1_max_abs_bias_V" (V), "level1_max_current_nA" (nA),
            "level1_max_abs_scan_slope" (A/A), "level1_rotation_deg" ([lo, hi] deg),
            "level1_feedback_cp_ci_range_dB" ([lo, hi] dB), "level1_max_abs_gvp_bias_pulse_du_V" (V),
            "gvp_execute_extra_confirmation" (str).
        """
        limits = self.controller_limits()
        legacy_map = {
            "max_bias_auto_V": "level1_max_abs_bias_V",
            "max_current_auto_nA": "level1_max_current_nA",
            "max_scan_slope_abs": "level1_max_abs_scan_slope",
        }
        for legacy_key, limit_key in legacy_map.items():
            if legacy_key in self.config and limit_key not in limits:
                limits[limit_key] = self.config[legacy_key]
        return limits

    def read_gxsm_dconf_settings(self):
        """Read gxsm main-window, controller and adjustment settings from dconf (read-only).

        Paths and keys come from the "controller.gxsm_dconf" config. Adjustment arrays are [upper, lower].

        Returns:
            dict: JSON-safe report with "enabled", "read_only", the three dconf paths, "main_window_current",
            "controller_current", "adjustments" (name -> dconf record, with "range" [min, max]), "comparison"
            (see compare_config_to_dconf_adjustments) and optional "errors"; or {"enabled", "error"/"note"} when
            disabled or dconf is missing.
        """
        cfg = self.controller_default("gxsm_dconf", {})
        if not cfg.get("enabled", True):
            return {"enabled": False, "note": "GXSM dconf readback disabled in controller config."}
        if shutil.which("dconf") is None:
            return {"enabled": True, "error": "`dconf` executable not found."}
        main_window_path = str(cfg.get("main_window_path", cfg.get("current_path", "")))
        controller_path = str(cfg.get("controller_path", ""))
        adjustment_path = str(cfg.get("adjustment_path", ""))
        main_window = {}
        controller_current = {}
        adjustments = {}
        errors = []
        main_window_keys = dict(cfg.get("main_window_keys", cfg.get("current_keys", {})))
        for name, key in main_window_keys.items():
            rec = self.dconf_read_value(main_window_path, key)
            main_window[name] = rec
            if rec.get("error"):
                errors.append(rec)
        for name, key in dict(cfg.get("controller_keys", {})).items():
            rec = self.dconf_read_value(controller_path, key)
            controller_current[name] = rec
            if rec.get("error"):
                errors.append(rec)
        for name, key in dict(cfg.get("adjustment_keys", {})).items():
            rec = self.dconf_read_value(adjustment_path, key)
            if isinstance(rec.get("value"), list) and len(rec["value"]) >= 2:
                upper = rec["value"][0]
                lower = rec["value"][1]
                rec["upper"] = upper
                rec["lower"] = lower
                rec["range"] = [min(lower, upper), max(lower, upper)]
                rec["note"] = "GXSM adjustment array: first value is upper, second is lower."
            adjustments[name] = rec
            if rec.get("error"):
                errors.append(rec)
        report = {
            "enabled": True,
            "read_only": True,
            "main_window_path": main_window_path,
            "controller_path": controller_path,
            "adjustment_path": adjustment_path,
            "main_window_current": main_window,
            "controller_current": controller_current,
            "adjustments": adjustments,
            "comparison": self.compare_config_to_dconf_adjustments(adjustments),
        }
        if errors:
            report["errors"] = errors
        return self.jsonable(report)

    def dconf_read_value(self, base_path, key):
        """Read one key with ``dconf read`` (2 s timeout).

        Args:
            base_path (str): dconf directory path, e.g. "/org/gnome/gxsm4/...".
            key (str): key name.

        Returns:
            dict: "path" (str), "raw" (str), "returncode" (int), "value" (Any, parsed literal or None), optional
            "stderr_note" (str) and "error" (str).
        """
        path = "{}{}".format(str(base_path).rstrip("/") + "/", key)
        try:
            proc = subprocess.run(
                ["dconf", "read", path],
                check=False,
                capture_output=True,
                text=True,
                timeout=2.0,
            )
        except Exception as exc:
            return {"path": path, "error": str(exc)}
        raw = (proc.stdout or "").strip()
        rec = {
            "path": path,
            "raw": raw,
            "returncode": proc.returncode,
        }
        if proc.stderr:
            rec["stderr_note"] = self.clean_dconf_stderr(proc.stderr)
        if proc.returncode != 0:
            rec["error"] = "dconf read returned {}".format(proc.returncode)
            return rec
        if raw == "":
            rec["value"] = None
        else:
            rec["value"] = self.parse_dconf_literal(raw)
        return rec

    def parse_dconf_literal(self, raw):
        """Parse a dconf/GVariant text literal into a Python value.

        Args:
            raw (str): dconf output, e.g. "[1.0, -1.0]" or "0.5".

        Returns:
            Any: Python literal, float, or the stripped text if neither parses.
        """
        text = str(raw).strip()
        try:
            return ast.literal_eval(text)
        except Exception:
            pass
        try:
            return float(text)
        except Exception:
            return text

    def clean_dconf_stderr(self, stderr):
        """Join non-empty stderr lines from dconf into one line.

        Args:
            stderr (str): raw stderr text.

        Returns:
            str: single-line stderr summary.
        """
        lines = [
            line.strip()
            for line in str(stderr).splitlines()
            if line.strip()
        ]
        return " ".join(lines)

    def compare_config_to_dconf_adjustments(self, adjustments):
        """Compare the copilot's Level-1 limits against gxsm dconf adjustment ranges.

        Args:
            adjustments (dict): name -> dconf record with "range" [min, max] (from read_gxsm_dconf_settings).

        Returns:
            dict: "checks" (list[dict]), "warnings" (checks with status "outside_gxsm_limit"), "note" (str).
        """
        limits = self.safety_limits()
        checks = []
        self.add_abs_limit_dconf_check(
            checks,
            "level1_max_abs_bias_V",
            limits.get("level1_max_abs_bias_V"),
            adjustments.get("dsp-fbs-bias"),
        )
        self.add_upper_limit_dconf_check(
            checks,
            "level1_max_current_nA",
            limits.get("level1_max_current_nA"),
            adjustments.get("dsp-fbs-mx0-current-set"),
        )
        self.add_range_dconf_check(
            checks,
            "level1_feedback_cp_ci_range_dB",
            limits.get("level1_feedback_cp_ci_range_dB"),
            adjustments.get("dsp-fbs-cp"),
            "dsp-fbs-cp",
        )
        self.add_range_dconf_check(
            checks,
            "level1_feedback_cp_ci_range_dB",
            limits.get("level1_feedback_cp_ci_range_dB"),
            adjustments.get("dsp-fbs-ci"),
            "dsp-fbs-ci",
        )
        self.add_abs_limit_dconf_check(
            checks,
            "level1_max_abs_scan_slope",
            limits.get("level1_max_abs_scan_slope"),
            adjustments.get("dsp-adv-scan-slope-x"),
            "dsp-adv-scan-slope-x",
        )
        self.add_abs_limit_dconf_check(
            checks,
            "level1_max_abs_scan_slope",
            limits.get("level1_max_abs_scan_slope"),
            adjustments.get("dsp-adv-scan-slope-y"),
            "dsp-adv-scan-slope-y",
        )
        warnings = [check for check in checks if check.get("status") == "outside_gxsm_limit"]
        return {
            "checks": checks,
            "warnings": warnings,
            "note": (
                "These checks compare this copilot's configured automatic limits "
                "against GXSM dconf adjustment limits. Values outside GXSM's "
                "limits may trigger a blocking GXSM warning/rejection dialog."
            ),
        }

    def add_abs_limit_dconf_check(self, checks, config_key, config_value, adjustment, refname=None):
        """Append a check that abs(config limit) fits inside the gxsm adjustment range.

        Args:
            checks (list[dict]): list to append to (modified in place).
            config_key (str): copilot safety limit key.
            config_value (float | None): configured limit; None skips the check.
            adjustment (dict | None): dconf record with "range" [min, max] and "path"; missing skips the check.
            refname (str | None, optional): gxsm refname for the report; defaults to the last path element.

        Returns:
            None.
        """
        if config_value is None or not adjustment or adjustment.get("range") is None:
            return
        gxsm_min, gxsm_max = adjustment["range"]
        allowed = min(abs(float(gxsm_min)), abs(float(gxsm_max)))
        status = "ok" if abs(float(config_value)) <= allowed else "outside_gxsm_limit"
        checks.append(
            {
                "config_key": config_key,
                "refname": refname or adjustment.get("path", "").rsplit("/", 1)[-1],
                "config_value": config_value,
                "gxsm_adjustment_range": adjustment["range"],
                "status": status,
            }
        )

    def add_upper_limit_dconf_check(self, checks, config_key, config_value, adjustment):
        """Append a check that a configured upper limit does not exceed the gxsm adjustment maximum.

        Args:
            checks (list[dict]): list to append to (modified in place).
            config_key (str): copilot safety limit key.
            config_value (float | None): configured limit; None skips the check.
            adjustment (dict | None): dconf record with "range" [min, max] and "path"; missing skips the check.

        Returns:
            None.
        """
        if config_value is None or not adjustment or adjustment.get("range") is None:
            return
        gxsm_min, gxsm_max = adjustment["range"]
        status = "ok" if float(config_value) <= float(gxsm_max) else "outside_gxsm_limit"
        checks.append(
            {
                "config_key": config_key,
                "refname": adjustment.get("path", "").rsplit("/", 1)[-1],
                "config_value": config_value,
                "gxsm_adjustment_range": adjustment["range"],
                "status": status,
            }
        )

    def add_range_dconf_check(self, checks, config_key, config_range, adjustment, refname):
        """Append a check that a configured [min, max] range lies inside the gxsm adjustment range.

        Args:
            checks (list[dict]): list to append to (modified in place).
            config_key (str): copilot safety limit key.
            config_range (Sequence[float] | None): configured [min, max]; None skips the check.
            adjustment (dict | None): dconf record with "range" [min, max]; missing skips the check.
            refname (str): gxsm refname for the report.

        Returns:
            None.
        """
        if config_range is None or not adjustment or adjustment.get("range") is None:
            return
        gxsm_min, gxsm_max = adjustment["range"]
        cfg_min, cfg_max = config_range
        status = (
            "ok"
            if float(gxsm_min) <= float(cfg_min) <= float(cfg_max) <= float(gxsm_max)
            else "outside_gxsm_limit"
        )
        checks.append(
            {
                "config_key": config_key,
                "refname": refname,
                "config_value": config_range,
                "gxsm_adjustment_range": adjustment["range"],
                "status": status,
            }
        )

    def read_monitors(self):
        """Gradio handler: read the live tip position monitor (GVP X/Y/Z monitors).

        Returns:
            tuple: (dict: JSON-safe monitor data or {"error", "traceback"}, str: status line).
        """
        try:
            rec = self.runner.get_live_tip_position_monitor()
            data = self.runner.data.get("live_tip_position") or rec.__dict__
            return self.jsonable(data), self.status_text()
        except Exception as exc:
            return {"error": str(exc), "traceback": traceback.format_exc()}, self.status_text()

    def read_xyz_monitor(self):
        """Gradio handler: read the fast XYZ monitor (controller volts, not A) with position context.

        Returns:
            tuple: (float | None: X monitor in V, float | None: Y monitor in V, float | None: Z monitor in V,
            dict: report with "timestamp", "source", "unit", "XYZ_monitor", "position_context" or
            {"error", "traceback"}).
        """
        try:
            data = self.runner.read_xyz_monitor()
            monitor = data.get("monitor") or [None, None, None]
            position = self.xyz_monitor_position_context(monitor)
            report = {
                "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "source": "gxsm4process.rt_query_xyz",
                "unit": "Volts, not Angstroms",
                "XYZ_monitor": data,
                "position_context": position,
            }
            return (
                monitor[0] if len(monitor) > 0 else None,
                monitor[1] if len(monitor) > 1 else None,
                monitor[2] if len(monitor) > 2 else None,
                self.jsonable(report),
            )
        except Exception as exc:
            report = {"error": str(exc), "traceback": traceback.format_exc()}
            return None, None, None, report

    def load_default_instrument_gains_cache(self):
        """Initialize the instrument gains cache from gui "live_readouts.instrument_gains_default".

        Falls back to Vxyz [12, 12, 24] and AVxyz [552, 552, 189.6] A/V when not configured. Sets
        ``self.instrument_gains_cache`` (keys "values", "raw", "updated_at", "updated_at_text", "error", "source").

        Returns:
            None.
        """
        default_gains = self.gui_default("live_readouts.instrument_gains_default", {})
        if not default_gains:
            default_gains = {
                "Vxyz": [12.0, 12.0, 24.0],
                "AVxyz": [552.0, 552.0, 189.60000228881836],
            }
        try:
            parsed = self.parse_instrument_gains(default_gains)
            self.instrument_gains_cache = {
                "values": parsed,
                "raw": default_gains,
                "updated_at": None,
                "updated_at_text": "default",
                "error": None,
                "source": "gui live_readouts.instrument_gains_default",
            }
        except Exception as exc:
            self.instrument_gains_cache = {
                "values": None,
                "raw": default_gains,
                "updated_at": None,
                "updated_at_text": "default",
                "error": "{}: {}".format(type(exc).__name__, exc),
                "source": "gui live_readouts.instrument_gains_default",
            }

    def read_fast_live_dashboard_fast_shm(self, gain_x_V=12.0, gain_y_V=12.0, gain_z_V=24.0):
        """Read the live dashboard from fast SHM monitors only (no PySHM calls, no gate).

        Args:
            gain_x_V (float, optional): external X piezo amplifier gain (V/V). Defaults to 12.0.
            gain_y_V (float, optional): external Y piezo amplifier gain (V/V). Defaults to 12.0.
            gain_z_V (float, optional): external Z piezo amplifier gain (V/V). Defaults to 24.0.

        Returns:
            tuple: (str: monitor HTML, dict: JSON-safe report), see read_fast_live_dashboard.
        """
        return self.read_fast_live_dashboard(
            gain_x_V,
            gain_y_V,
            gain_z_V,
            include_pyshm=False,
        )

    def read_fast_live_dashboard_fast_shm_html(self, gain_x_V=12.0, gain_y_V=12.0, gain_z_V=24.0):
        """Timer handler: return only the minimal fast-SHM monitor HTML (see read_fast_live_dashboard_ultra_html).

        Args:
            gain_x_V (float, optional): external X piezo amplifier gain (V/V). Defaults to 12.0.
            gain_y_V (float, optional): external Y piezo amplifier gain (V/V). Defaults to 12.0.
            gain_z_V (float, optional): external Z piezo amplifier gain (V/V). Defaults to 24.0.

        Returns:
            str: monitor HTML.
        """
        return self.read_fast_live_dashboard_ultra_html(
            gain_x_V,
            gain_y_V,
            gain_z_V,
        )

    def read_fast_live_dashboard_ultra_html(self, gain_x_V=12.0, gain_y_V=12.0, gain_z_V=24.0):
        """Minimal 5 Hz read-only monitor path.

        This avoids per-tick action history, JSON serialization, instrument-gain
        refresh, GVP monitor reads, disk-backed hazard overlays, and calibration
        fitting.  It only reads the fast mapped SHM monitors that are safe to
        sample frequently.

        Args:
            gain_x_V (float, optional): external X piezo amplifier gain (V/V). Defaults to 12.0.
            gain_y_V (float, optional): external Y piezo amplifier gain (V/V). Defaults to 12.0.
            gain_z_V (float, optional): external Z piezo amplifier gain (V/V). Defaults to 24.0.

        Returns:
            str: monitor HTML (XYZ in V and A, bias V, current nA, GVP u V, PAC amplitude mV, dFreq Hz) or an
            HTML error box.
        """
        try:
            gxsm = self.runner.connect()
            xyz = gxsm.rt_query_xyz()
            rpspmc = self.jsonable(gxsm.rt_query_rpspmc())
            monitor = xyz.get("monitor") or [None, None, None]
            values = {
                "x_monitor_V": monitor[0] if len(monitor) > 0 else None,
                "y_monitor_V": monitor[1] if len(monitor) > 1 else None,
                "z_monitor_V": monitor[2] if len(monitor) > 2 else None,
                "bias_V": rpspmc.get("bias"),
                "current_nA": rpspmc.get("current"),
                "gvp_u_V": (rpspmc.get("gvp") or {}).get("u"),
                "pac_ampl_mV": (rpspmc.get("pac") or {}).get("ampl"),
                "pac_dfreq_Hz": (rpspmc.get("pac") or {}).get("dfreq"),
            }
            values["x_monitor_A"] = self.controller_volts_to_angstrom("X", values["x_monitor_V"])
            values["y_monitor_A"] = self.controller_volts_to_angstrom("Y", values["y_monitor_V"])
            values["z_monitor_A"] = self.controller_volts_to_angstrom("Z", values["z_monitor_V"])
            gains = {
                "x": max(abs(float(gain_x_V)), 1e-9),
                "y": max(abs(float(gain_y_V)), 1e-9),
                "z": max(abs(float(gain_z_V)), 1e-9),
            }
            return self.live_monitor_fast_html(values, gains)
        except Exception as exc:
            return (
                "<div style='border:1px solid #c62828;border-radius:6px;"
                "padding:10px;background:#fff0f0;color:#7f0000'>"
                "<b>Live Microscope Monitor read failed</b><br>{}</div>"
            ).format(html.escape("{}: {}".format(type(exc).__name__, exc)))

    def read_fast_live_dashboard(self, gain_x_V=12.0, gain_y_V=12.0, gain_z_V=24.0, include_pyshm=True):
        """Read XYZ/RPSPMC monitors (optionally GVP position via PySHM) and build the live dashboard.

        With ``include_pyshm`` the call takes the operation gate (non-blocking) and also refreshes instrument
        gains and the live XY calibration source data.

        Args:
            gain_x_V (float, optional): external X piezo amplifier gain (V/V). Defaults to 12.0.
            gain_y_V (float, optional): external Y piezo amplifier gain (V/V). Defaults to 12.0.
            gain_z_V (float, optional): external Z piezo amplifier gain (V/V). Defaults to 24.0.
            include_pyshm (bool, optional): also read instrument gains and GVP position monitors. Defaults to True.

        Returns:
            tuple: (str: monitor HTML, dict: JSON-safe report with "timestamp", "units", "values" (monitor V,
            min/max V, A conversions, bias V, current nA, gvp_u V, pac_ampl mV, pac_dfreq Hz, GVP X/Y/Z A, effective
            piezo V), "XYZ_monitor", "GVP_position_monitor", "live_xy_calibration", "instrument_gains", "rpspmc";
            or the gate-blocked dict / {"error", "traceback"}).
        """
        operation_locked = False
        if include_pyshm:
            operation_blocked = self.acquire_microscope_operation(
                "full live monitor refresh",
                blocking=False,
            )
            if operation_blocked:
                return self.live_monitor_html({}, {}), self.jsonable(operation_blocked)
            operation_locked = True
        try:
            gains = {
                "x": max(abs(float(gain_x_V)), 1e-9),
                "y": max(abs(float(gain_y_V)), 1e-9),
                "z": max(abs(float(gain_z_V)), 1e-9),
            }
            xyz = self.runner.read_xyz_monitor()
            rpspmc = self.runner.read_rpspmc_monitor()
            if include_pyshm:
                instrument_gains = self.read_instrument_gains_cached()
            else:
                instrument_gains = dict(self.instrument_gains_cache)
            gvp_monitor = {}
            if include_pyshm:
                try:
                    self.runner.get_live_tip_position_monitor(collect_as="live_dashboard_gvp_position")
                    gvp_monitor = self.runner.data.get("live_dashboard_gvp_position", {}) or {}
                except Exception as exc:
                    gvp_monitor = {"error": "{}: {}".format(type(exc).__name__, exc)}
            else:
                gvp_monitor = {
                    "status": "skipped",
                    "reason": "fast SHM timer mode uses rt_query_xyz and rt_query_rpspmc only",
                }
            monitor = xyz.get("monitor") or [None, None, None]
            monitor_min = xyz.get("monitor_min") or [None, None, None]
            monitor_max = xyz.get("monitor_max") or [None, None, None]
            values = {
                "x_monitor_V": monitor[0] if len(monitor) > 0 else None,
                "y_monitor_V": monitor[1] if len(monitor) > 1 else None,
                "z_monitor_V": monitor[2] if len(monitor) > 2 else None,
                "x_monitor_min_V": monitor_min[0] if len(monitor_min) > 0 else None,
                "y_monitor_min_V": monitor_min[1] if len(monitor_min) > 1 else None,
                "z_monitor_min_V": monitor_min[2] if len(monitor_min) > 2 else None,
                "x_monitor_max_V": monitor_max[0] if len(monitor_max) > 0 else None,
                "y_monitor_max_V": monitor_max[1] if len(monitor_max) > 1 else None,
                "z_monitor_max_V": monitor_max[2] if len(monitor_max) > 2 else None,
                "bias_V": rpspmc.get("bias"),
                "current_nA": rpspmc.get("current"),
                "gvp_u_V": (rpspmc.get("gvp") or {}).get("u"),
                "pac_ampl_mV": (rpspmc.get("pac") or {}).get("ampl"),
                "pac_dfreq_Hz": (rpspmc.get("pac") or {}).get("dfreq"),
                "rpspmc_time_s": rpspmc.get("time"),
                "gvp_x_A": gvp_monitor.get("dsp-GVP-XS-MONITOR"),
                "gvp_y_A": gvp_monitor.get("dsp-GVP-YS-MONITOR"),
                "gvp_zs_A": gvp_monitor.get("dsp-GVP-ZS-MONITOR"),
            }
            values["x_monitor_A_from_gains"] = self.controller_volts_to_angstrom("X", values["x_monitor_V"])
            values["y_monitor_A_from_gains"] = self.controller_volts_to_angstrom("Y", values["y_monitor_V"])
            values["z_monitor_A_from_gains"] = self.controller_volts_to_angstrom("Z", values["z_monitor_V"])
            for axis in ("x", "y", "z"):
                values["{}_monitor_min_A".format(axis)] = self.controller_volts_to_angstrom(
                    axis.upper(),
                    values.get("{}_monitor_min_V".format(axis)),
                )
                values["{}_monitor_max_A".format(axis)] = self.controller_volts_to_angstrom(
                    axis.upper(),
                    values.get("{}_monitor_max_V".format(axis)),
                )
                min_a = self.float_or_none(values.get("{}_monitor_min_A".format(axis)))
                max_a = self.float_or_none(values.get("{}_monitor_max_A".format(axis)))
                if min_a is not None and max_a is not None:
                    values["{}_monitor_abs_limit_A".format(axis)] = max(abs(min_a), abs(max_a))
            values["x_monitor_A_if_amp_gain_applied"] = self.mul_or_none(
                values["x_monitor_A_from_gains"],
                (instrument_gains.get("values") or {}).get("X_amplifier_gain", 1.0),
            )
            values["y_monitor_A_if_amp_gain_applied"] = self.mul_or_none(
                values["y_monitor_A_from_gains"],
                (instrument_gains.get("values") or {}).get("Y_amplifier_gain", 1.0),
            )
            values["z_monitor_A_if_amp_gain_applied"] = self.mul_or_none(
                values["z_monitor_A_from_gains"],
                (instrument_gains.get("values") or {}).get("Z_amplifier_gain", 1.0),
            )
            values["x_monitor_A"] = self.float_or_none(values["x_monitor_A_from_gains"])
            values["y_monitor_A"] = self.float_or_none(values["y_monitor_A_from_gains"])
            values["z_monitor_A"] = self.float_or_none(values["z_monitor_A_from_gains"])
            values["xy_monitor_A_source"] = (
                "rt_query_xyz fast SHM volts converted with gxsm.get_instrument_gains()"
            )
            values["z_monitor_A_source"] = (
                "rt_query_xyz fast SHM volts converted with gxsm.get_instrument_gains()"
            )
            self.update_live_xy_calibration(values)
            values["x_effective_piezo_V"] = self.mul_or_none(values["x_monitor_V"], gains["x"])
            values["y_effective_piezo_V"] = self.mul_or_none(values["y_monitor_V"], gains["y"])
            values["z_effective_piezo_V"] = self.mul_or_none(values["z_monitor_V"], gains["z"])
            html = self.live_monitor_html(values, gains)
            report = {
                "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "units": {
                    "xyz_monitor": "Volts, not Angstroms",
                    "xyz_monitor_A": "Angstroms from rt_query_xyz fast SHM controller volts via gxsm.get_instrument_gains(): A = Vmonitor * AVxyz",
                    "xyz_effective_piezo": "Volts after external amplifier gain",
                    "bias": "V",
                    "current": "nA",
                    "gvp_u": "V",
                    "pac_ampl": "mV",
                    "pac_dfreq": "Hz",
                },
                "xyz_external_amplifier_gain": gains,
                "values": values,
                "XYZ_monitor": xyz,
                "GVP_position_monitor": gvp_monitor,
                "live_xy_calibration": self.live_xy_calibration,
                "instrument_gains": instrument_gains,
                "include_pyshm": bool(include_pyshm),
                "rpspmc": rpspmc,
            }
            if operation_locked:
                self.release_microscope_operation()
                operation_locked = False
            return html, self.jsonable(report)
        except Exception as exc:
            report = {"error": str(exc), "traceback": traceback.format_exc()}
            if operation_locked:
                self.release_microscope_operation()
            return self.live_monitor_html({}, {}), report

    def read_instrument_gains_cached(self, max_age_s=10.0):
        """Return instrument gains from gxsm, cached for ``max_age_s``.

        Args:
            max_age_s (float, optional): cache lifetime in s. Defaults to 10.0.

        Returns:
            dict: cache copy with "values" (dict from parse_instrument_gains or None), "raw", "updated_at"
            (float, epoch s), "updated_at_text" (str), "error" (str | None), "source" (str).
        """
        now = time.time()
        updated = self.instrument_gains_cache.get("updated_at")
        if (
            self.instrument_gains_cache.get("values") is not None
            and updated is not None
            and now - float(updated) <= float(max_age_s)
        ):
            return dict(self.instrument_gains_cache)
        try:
            gxsm = self.runner.connect()
            values = gxsm.get_instrument_gains()
            parsed = self.parse_instrument_gains(values)
            self.instrument_gains_cache = {
                "values": parsed,
                "raw": values,
                "updated_at": now,
                "updated_at_text": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "error": None,
                "source": "gxsm.get_instrument_gains()",
            }
        except Exception as exc:
            self.instrument_gains_cache = {
                "values": None,
                "raw": None,
                "updated_at": now,
                "updated_at_text": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "error": "{}: {}".format(type(exc).__name__, exc),
                "source": "gxsm.get_instrument_gains()",
            }
        return dict(self.instrument_gains_cache)

    def parse_instrument_gains(self, values):
        """Normalize gxsm.get_instrument_gains() output.

        Args:
            values (dict | Sequence[float]): dict with "Vxyz" (amplifier gains) and "AVxyz" (A per controller
                monitor V) plus other gains, or a legacy sequence [VX, VY, VZ, AVX, AVY, AVZ].

        Returns:
            dict: "X/Y/Z_amplifier_gain" (float | None), "X/Y/Z_A_to_V" (float | None, A/V), for dict input also
            "X/Y/Z_A_per_controller_V", "BiasGain", "IVC-nAmpere2V", "IVC-A/V", "nNewton2V", "dHertz2V", "eV2V";
            plus "raw_names" (list[str]) and "note" (str).
        """
        if isinstance(values, dict):
            vxyz = list(values.get("Vxyz") or values.get("Vxyz0") or [])
            avxyz = list(values.get("AVxyz") or values.get("AVxyz0") or [])
            parsed = {
                "X_amplifier_gain": float(vxyz[0]) if len(vxyz) > 0 else None,
                "Y_amplifier_gain": float(vxyz[1]) if len(vxyz) > 1 else None,
                "Z_amplifier_gain": float(vxyz[2]) if len(vxyz) > 2 else None,
                "X_A_per_controller_V": float(avxyz[0]) if len(avxyz) > 0 else None,
                "Y_A_per_controller_V": float(avxyz[1]) if len(avxyz) > 1 else None,
                "Z_A_per_controller_V": float(avxyz[2]) if len(avxyz) > 2 else None,
                "X_A_to_V": float(avxyz[0]) if len(avxyz) > 0 else None,
                "Y_A_to_V": float(avxyz[1]) if len(avxyz) > 1 else None,
                "Z_A_to_V": float(avxyz[2]) if len(avxyz) > 2 else None,
                "raw_names": ["Vxyz", "AVxyz"],
                "BiasGain": values.get("BiasGain"),
                "IVC-nAmpere2V": values.get("IVC-nAmpere2V"),
                "IVC-A/V": values.get("IVC-A/V"),
                "nNewton2V": values.get("nNewton2V"),
                "dHertz2V": values.get("dHertz2V"),
                "eV2V": values.get("eV2V"),
                "note": (
                    "gxsm.get_instrument_gains() returned a dict. Vxyz are "
                    "X/Y/Z amplifier gains. For rt_query_xyz() fast SHM "
                    "monitor volts, AVxyz are used directly as Angstrom per "
                    "monitor Volt: A = Vmonitor * AVxyz. Vxyz is displayed as "
                    "the external amplifier gain/reference, not applied again."
                ),
            }
            return parsed

        seq = list(values)
        parsed = {
            "X_amplifier_gain": float(seq[0]) if len(seq) > 0 else None,
            "Y_amplifier_gain": float(seq[1]) if len(seq) > 1 else None,
            "Z_amplifier_gain": float(seq[2]) if len(seq) > 2 else None,
            "X_A_to_V": float(seq[3]) if len(seq) > 3 else None,
            "Y_A_to_V": float(seq[4]) if len(seq) > 4 else None,
            "Z_A_to_V": float(seq[5]) if len(seq) > 5 else None,
            "raw_names": ["VX", "VY", "VZ", "AVX", "AVY", "AVZ"],
            "note": (
                "gxsm.get_instrument_gains() returns X/Y/Z amplifier gains "
                "followed by Angstrom-to-Volt conversion factors after the "
                "amplifier gains are applied."
            ),
        }
        return parsed

    def controller_volts_to_angstrom(self, axis, raw_V):
        """Convert a raw controller monitor voltage to A using the cached instrument gains.

        Args:
            axis (str): "X", "Y" or "Z".
            raw_V (float | None): monitor voltage in V.

        Returns:
            float | None: position in A, or None if not convertible.
        """
        gains = InstrumentGains.from_parsed(self.instrument_gains_cache.get("values") or {})
        return gains.controller_volts_to_A(axis, raw_V)

    def read_dconf_scan_range_cached(self, max_age_s=10.0):
        """Return the gxsm scan RangeX/RangeY (A) from dconf, falling back to runner scan settings; cached.

        Args:
            max_age_s (float, optional): cache lifetime in s. Defaults to 10.0.

        Returns:
            dict: "values" ({"RangeX", "RangeY"} in A, or None), "updated_at" (float, epoch s), "updated_at_text"
            (str), "error" (str | None), "source" (str).
        """
        now = time.time()
        updated = self.dconf_scan_range_cache.get("updated_at")
        if (
            self.dconf_scan_range_cache.get("values") is not None
            and updated is not None
            and now - float(updated) <= float(max_age_s)
        ):
            return dict(self.dconf_scan_range_cache)
        values = {}
        error = None
        try:
            cfg = self.controller_default("gxsm_dconf", {})
            main_window_path = str(cfg.get("main_window_path", cfg.get("current_path", "")))
            main_window_keys = dict(cfg.get("main_window_keys", cfg.get("current_keys", {})))
            for name in ("RangeX", "RangeY"):
                key = main_window_keys.get(name)
                if not key:
                    continue
                rec = self.dconf_read_value(main_window_path, key)
                if rec.get("value") is not None:
                    values[name] = float(rec["value"])
        except Exception as exc:
            error = "{}: {}".format(type(exc).__name__, exc)
        if not values:
            try:
                settings = self.runner._scan_settings(None)
                for name in ("RangeX", "RangeY"):
                    if settings.get(name) is not None:
                        values[name] = float(settings[name])
            except Exception as exc:
                error = error or "{}: {}".format(type(exc).__name__, exc)
        self.dconf_scan_range_cache = {
            "values": values or None,
            "updated_at": now,
            "updated_at_text": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "error": error,
            "source": "GXSM dconf main-window range-x/range-y, fallback runner scan settings",
        }
        return dict(self.dconf_scan_range_cache)

    def live_xy_range_A(self):
        """Return the largest current scan range for the live XY display.

        Returns:
            tuple: (float: range in A, > 0; falls back to gui "live_readouts.xy_range_A", dict: dconf range cache
            record).
        """
        rec = self.read_dconf_scan_range_cached()
        values = rec.get("values") or {}
        candidates = []
        for key in ("RangeX", "RangeY"):
            try:
                val = abs(float(values.get(key)))
                if np.isfinite(val) and val > 0:
                    candidates.append(val)
            except Exception:
                pass
        if not candidates:
            try:
                settings = self.live_xy_scan_settings()
                for key in ("RangeX", "RangeY"):
                    val = abs(float(settings.get(key)))
                    if np.isfinite(val) and val > 0:
                        candidates.append(val)
            except Exception:
                pass
        if not candidates:
            fallback = self.gui_default("live_readouts.xy_range_A", 1000.0)
            candidates.append(float(fallback))
        range_A = max(candidates)
        return max(float(range_A), 1e-9), rec

    def live_scan_half_ranges_A(self):
        """Return half the current scan ranges (A) for the live XY gauges.

        Returns:
            dict: "x_half_A" (float, A), "y_half_A" (float, A), "max_half_A" (float, A), "source" (dict, dconf
            range cache record).
        """
        rec = self.read_dconf_scan_range_cached()
        values = rec.get("values") or {}
        fallback = None
        try:
            fallback = self.live_xy_scan_settings()
        except Exception:
            fallback = {}

        def one_axis(name, default):
            """Return half of a scan range from dconf values, then runner settings, else the default.

            Args:
                name (str): "RangeX" or "RangeY".
                default (float): half range in A used when no positive finite range is available.

            Returns:
                float: half range in A.
            """
            for source in (values,):
                try:
                    val = abs(float(source.get(name)))
                    if np.isfinite(val) and val > 0:
                        return 0.5 * val
                except Exception:
                    pass
            for source in (fallback,):
                try:
                    val = abs(float(source.get(name)))
                    if np.isfinite(val) and val > 0:
                        return 0.5 * val
                except Exception:
                    pass
            return float(default)

        default_half = 0.5 * float(self.gui_default("live_readouts.xy_range_A", 1000.0))
        x_half = one_axis("RangeX", default_half)
        y_half = one_axis("RangeY", default_half)
        return {
            "x_half_A": max(float(x_half), 1e-9),
            "y_half_A": max(float(y_half), 1e-9),
            "max_half_A": max(float(x_half), float(y_half), 1e-9),
            "source": rec,
        }

    def read_dconf_xyz_limits_cached(self, max_age_s=10.0):
        """Return XYZ display limits (A) from scan half-ranges and the dconf Z position adjustment; cached.

        Args:
            max_age_s (float, optional): cache lifetime in s. Defaults to 10.0.

        Returns:
            dict: "values" (dict with "x_abs_limit_A", "y_abs_limit_A", "xy_source", "z_abs_limit_A",
            "z_adjustment_range_A" [min, max], "z_source"; or None), "updated_at" (float), "updated_at_text" (str),
            "error" (str | None), "source" (str).
        """
        now = time.time()
        updated = self.dconf_xyz_limit_cache.get("updated_at")
        if (
            self.dconf_xyz_limit_cache.get("values") is not None
            and updated is not None
            and now - float(updated) <= float(max_age_s)
        ):
            return dict(self.dconf_xyz_limit_cache)
        values = {}
        error = None
        try:
            half = self.live_scan_half_ranges_A()
            values["x_abs_limit_A"] = half["x_half_A"]
            values["y_abs_limit_A"] = half["y_half_A"]
            values["xy_source"] = "GXSM dconf main-window range-x/range-y current values"
        except Exception as exc:
            error = "{}: {}".format(type(exc).__name__, exc)
        try:
            cfg = self.controller_default("gxsm_dconf", {})
            adjustment_path = str(cfg.get("adjustment_path", ""))
            z_key = dict(cfg.get("adjustment_keys", {})).get(
                "dsp-adv-dsp-zpos-ref",
                "dsp-adv-dsp-zpos-ref",
            )
            rec = self.dconf_read_value(adjustment_path, z_key)
            if isinstance(rec.get("value"), list) and len(rec["value"]) >= 2:
                upper = float(rec["value"][0])
                lower = float(rec["value"][1])
                values["z_abs_limit_A"] = max(abs(upper), abs(lower))
                values["z_adjustment_range_A"] = [min(lower, upper), max(lower, upper)]
                values["z_source"] = rec.get("path")
        except Exception as exc:
            error = error or "{}: {}".format(type(exc).__name__, exc)
        self.dconf_xyz_limit_cache = {
            "values": values or None,
            "updated_at": now,
            "updated_at_text": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "error": error,
            "source": "GXSM dconf XYZ display limits",
        }
        return dict(self.dconf_xyz_limit_cache)

    def axis_A_per_controller_V(self, axis):
        """Return the absolute A-per-controller-volt scale for an axis from the cached instrument gains.

        Args:
            axis (str): "X", "Y" or "Z".

        Returns:
            float | None: scale in A/V, or None if unknown or ~0.
        """
        gains = InstrumentGains.from_parsed(self.instrument_gains_cache.get("values") or {})
        scale = gains.axis_scale_A_per_V(axis)
        try:
            if scale is not None and np.isfinite(float(scale)) and abs(float(scale)) > 1e-12:
                return abs(float(scale))
        except Exception:
            pass
        return None

    def axis_A_per_configured_controller_V(self, axis):
        """Alias of axis_A_per_controller_V.

        Args:
            axis (str): "X", "Y" or "Z".

        Returns:
            float | None: scale in A/V, or None.
        """
        return self.axis_A_per_controller_V(axis)

    def z_local_gauge_limit_A(self, values, gauge_limits):
        """Return the Z gauge full-scale limit in A.

        Args:
            values (dict): live monitor values (passed through, unused).
            gauge_limits (dict): gauge limits; "z_monitor_A" (A) is the fallback (default 1000 A).

        Returns:
            float: Z gauge limit in A (> 0).
        """
        return self.live_monitor_axis_limit_A(values, "z", gauge_limits.get("z_monitor_A", 1000.0))

    def live_monitor_axis_limit_A(self, values, axis, fallback):
        """Return a gauge full-scale limit in A from configured raw-volt limits and the instrument gains.

        Uses gui "live_readouts.gauge_limits.<axis>_raw_V" (or "xy_raw_V") times the A/V scale.

        Args:
            values (dict): live monitor values (unused).
            axis (str): "x", "y" or "z".
            fallback (float): limit in A when no raw limit or scale is available.

        Returns:
            float: limit in A (> 0).
        """
        axis = str(axis).lower()
        gauge_limits = self.gui_default("live_readouts.gauge_limits", {})
        raw_limit = self.float_or_none(gauge_limits.get("{}_raw_V".format(axis)))
        if raw_limit is None:
            raw_limit = self.float_or_none(gauge_limits.get("xy_raw_V"))
        scale = self.axis_A_per_configured_controller_V(axis.upper())
        if raw_limit is not None and scale is not None:
            return max(abs(float(raw_limit) * float(scale)), 1e-9)
        return max(abs(float(fallback)), 1e-9)

    def mul_or_none(self, value, factor):
        """Multiply two values as floats, returning None on None/invalid input.

        Args:
            value (Any): first factor (None -> None).
            factor (Any): second factor.

        Returns:
            float | None: product or None.
        """
        try:
            if value is None:
                return None
            return float(value) * float(factor)
        except Exception:
            return None

    def float_or_none(self, value):
        """Convert to a finite float or None.

        Args:
            value (Any): value to convert.

        Returns:
            float | None: finite float, or None for None, non-numeric or non-finite input.
        """
        try:
            if value is None:
                return None
            val = float(value)
            return float(val) if np.isfinite(val) else None
        except Exception:
            return None

    def first_float(self, *values):
        """Return the first argument convertible to a finite float.

        Args:
            *values (Any): candidate values in priority order.

        Returns:
            float | None: first finite float, or None.
        """
        for value in values:
            val = self.float_or_none(value)
            if val is not None:
                return val
        return None

    def fmt6(self, value):
        """Format a number with 6 significant digits.

        Args:
            value (Any): number to format.

        Returns:
            str: "{:.6g}" formatted value, or "n/a" for None/non-finite/non-numeric input.
        """
        if value is None:
            return "n/a"
        try:
            if not np.isfinite(float(value)):
                return "n/a"
            return "{:.6g}".format(float(value))
        except Exception:
            return "n/a"

    def update_live_xy_calibration(self, values):
        """Fit local ScanX/Y Angstrom as an affine function of raw controller Volts.

        A simple local_A/raw_V ratio causes a 1/x artifact while scanning.  Use
        recent live samples and fit `local_A = slope * raw_V + intercept`
        instead.  The fitted inverse then maps known hazard local-A positions
        back into the fixed raw-voltage panel.

        Keeps the last 240 distinct samples per axis; fits only with >= 12 samples spanning >= 0.25 V and
        >= 25 A. Updates ``self.live_xy_calibration`` in place.

        Args:
            values (dict): live values with "x_monitor_V"/"y_monitor_V" (V) and "gvp_x_A"/"gvp_y_A" (A).

        Returns:
            None.
        """
        updated = False
        for axis, v_key, a_key in (
            ("x", "x_monitor_V", "gvp_x_A"),
            ("y", "y_monitor_V", "gvp_y_A"),
        ):
            try:
                volts = float(values.get(v_key))
                ang = float(values.get(a_key))
            except Exception:
                continue
            if not (np.isfinite(volts) and np.isfinite(ang)):
                continue
            samples = self.live_xy_calibration_samples.setdefault(axis, [])
            if samples:
                last_v, last_a = samples[-1]
                if abs(last_v - volts) < 1e-4 and abs(last_a - ang) < 0.05:
                    continue
            samples.append((volts, ang))
            del samples[:-240]
            if len(samples) < 12:
                continue
            arr = np.asarray(samples, dtype=float)
            v = arr[:, 0]
            a = arr[:, 1]
            v_span = float(np.nanmax(v) - np.nanmin(v))
            a_span = float(np.nanmax(a) - np.nanmin(a))
            if v_span < 0.25 or a_span < 25.0:
                continue
            try:
                slope, intercept = np.polyfit(v, a, 1)
            except Exception:
                continue
            if not np.isfinite(slope) or abs(float(slope)) < 1e-9:
                continue
            residual = a - (slope * v + intercept)
            rms = float(np.sqrt(np.nanmean(residual * residual)))
            if not np.isfinite(rms):
                continue
            self.live_xy_calibration["{}_slope_A_per_V".format(axis)] = float(slope)
            self.live_xy_calibration["{}_intercept_A".format(axis)] = float(intercept)
            self.live_xy_calibration["sample_count"][axis] = len(samples)
            self.live_xy_calibration["{}_fit_rms_A".format(axis)] = rms
            updated = True
        if updated:
            self.live_xy_calibration["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
            self.live_xy_calibration["source"] = "linear fit: GVP local ScanX/ScanY A = slope * raw rt_query_xyz V + intercept"

    def local_scan_A_to_raw_V(self, axis, local_A):
        """Map a local scan coordinate (A) to the raw monitor voltage via the inverse live XY fit.

        Args:
            axis (str): "x" or "y".
            local_A (float): local scan position in A.

        Returns:
            float | None: raw controller voltage in V, or None if the axis is not calibrated.
        """
        slope = self.live_xy_calibration.get("{}_slope_A_per_V".format(axis))
        intercept = self.live_xy_calibration.get("{}_intercept_A".format(axis))
        if slope is None or intercept is None:
            return None
        slope = float(slope)
        if abs(slope) < 1e-9:
            return None
        return (float(local_A) - float(intercept)) / slope

    def gauge_row(self, label, value, unit, limit, bipolar=True, danger_note=""):
        """Render one horizontal bar gauge row as HTML.

        The bar turns red at >= 90 % of the limit.

        Args:
            label (str): row label.
            value (float | None): value to display (non-finite shows "n/a" and a grey bar).
            unit (str): unit text, e.g. "A", "V", "nA".
            limit (float | None): full-scale magnitude (None -> 1.0).
            bipolar (bool, optional): centered +/-limit scale (True) or 0..limit (False). Defaults to True.
            danger_note (str, optional): optional red note under the row (HTML). Defaults to "".

        Returns:
            str: HTML snippet.
        """
        try:
            v = float(value)
            finite = np.isfinite(v)
        except Exception:
            v = 0.0
            finite = False
        limit = max(abs(float(limit or 1.0)), 1e-9)
        if bipolar:
            pct = 50.0 + 50.0 * max(-1.0, min(1.0, v / limit))
            zero = 50.0
            left = min(zero, pct)
            width = abs(pct - zero)
            scale = "+/-{} {}".format(self.fmt6(limit), unit)
        else:
            pct = 100.0 * max(0.0, min(1.0, v / limit))
            left = 0.0
            width = pct
            zero = 0.0
            scale = "0..{} {}".format(self.fmt6(limit), unit)
        color = "#2f80ed" if finite else "#888"
        if finite and abs(v) >= 0.9 * limit:
            color = "#c62828"
        value_text = "{} {}".format(self.fmt6(value), unit)
        note = (
            "<div style='font-size:11px;color:#b00020;margin-top:2px'>{}</div>".format(danger_note)
            if danger_note else ""
        )
        return """
<div style="display:grid;grid-template-columns:150px 105px 1fr 95px;gap:8px;align-items:center;margin:5px 0;font-family:system-ui,-apple-system,Segoe UI,sans-serif">
  <div style="font-weight:600">{label}</div>
  <div style="font-variant-numeric:tabular-nums">{value}</div>
  <div style="position:relative;height:14px;background:#e7e7e7;border:1px solid #c9c9c9;border-radius:3px;overflow:hidden">
    <div style="position:absolute;left:{left:.3f}%;width:{width:.3f}%;height:100%;background:{color};opacity:.85"></div>
    <div style="position:absolute;left:{zero:.3f}%;width:1px;height:100%;background:#333;opacity:.75"></div>
  </div>
  <div style="font-size:11px;color:#555">{scale}</div>
</div>
{note}
""".format(
            label=label,
            value=value_text,
            left=left,
            width=width,
            zero=zero,
            color=color,
            scale=scale,
            note=note,
        )

    def known_large_hazards_for_live_xy(self, max_items=80, include_memory_file=True):
        """Collect known large hazards (world A) from the latest planner analysis and landscape memory.

        Only hazards flagged "count_for_offset_stop" or "avoid_for_clean_area" are kept; pixel positions are
        converted to world coordinates when needed; duplicates within ~10 A are dropped. Sorted: offset-stop
        hazards first, then by descending |dz_peak_A|.

        Args:
            max_items (int, optional): maximum number of hazards returned. Defaults to 80.
            include_memory_file (bool, optional): also read <output_dir>/landscape_memory.json. Defaults to True.

        Returns:
            list[dict]: hazard dicts (original keys plus "world_x_A"/"world_y_A" (float, A), "memory_timestamp",
            "scan_settings" (dict), "source" (str)).
        """
        entries = []
        latest = self.tip_planner_state.get("last_analysis") if hasattr(self, "tip_planner_state") else None
        if isinstance(latest, dict) and latest.get("hazards") is not None:
            entries.append(
                {
                    "timestamp": latest.get("timestamp") or "latest_planner_analysis",
                    "source": "latest_planner_analysis",
                    "settings": latest.get("settings") or {},
                    "hazards": latest.get("hazards", []),
                }
            )
        path = self.output_dir / "landscape_memory.json"
        if include_memory_file and path.exists():
            try:
                data = json.loads(path.read_text())
            except Exception:
                data = []
            if isinstance(data, dict):
                file_entries = data.get("entries", [])
                if not file_entries and data.get("hazards") is not None:
                    file_entries = [data]
            elif isinstance(data, list):
                file_entries = data
            else:
                file_entries = []
            entries.extend(file_entries)
        hazards = []
        seen = set()
        for entry in entries:
            entry_settings = entry.get("settings") or {}
            if not entry_settings and isinstance(latest, dict):
                entry_settings = latest.get("settings") or {}
            for hazard in entry.get("hazards", []) or []:
                if not (hazard.get("count_for_offset_stop") or hazard.get("avoid_for_clean_area")):
                    continue
                wx = hazard.get("world_x_A")
                wy = hazard.get("world_y_A")
                if (wx is None or wy is None) and hazard.get("px") is not None and hazard.get("py") is not None:
                    try:
                        world = self.nav.pixel_to_world_coordinates(
                            hazard.get("px"),
                            hazard.get("py"),
                            settings=entry_settings,
                            channel=0,
                        )
                        wx = world.get("world_x_A")
                        wy = world.get("world_y_A")
                    except Exception:
                        wx = None
                        wy = None
                if wx is None or wy is None:
                    continue
                try:
                    wx = float(wx)
                    wy = float(wy)
                except Exception:
                    continue
                key = (round(wx / 10.0), round(wy / 10.0))
                if key in seen:
                    continue
                seen.add(key)
                item = dict(hazard)
                item["world_x_A"] = wx
                item["world_y_A"] = wy
                item["memory_timestamp"] = entry.get("timestamp")
                item["scan_settings"] = dict(entry_settings or {})
                item["source"] = entry.get("source") or (
                    "latest_planner_analysis"
                    if entry.get("timestamp") == "latest_planner_analysis"
                    else "landscape_memory"
                )
                hazards.append(item)
        hazards.sort(
            key=lambda item: (
                0 if item.get("count_for_offset_stop") else 1,
                -abs(float(item.get("dz_peak_A", 0.0) or 0.0)),
            )
        )
        return hazards[:int(max_items)]

    def live_xy_scan_settings(self):
        """Return current scan settings for the live XY display, falling back to the last planner analysis.

        Returns:
            dict: scan settings with keys such as "RangeX"/"RangeY" (A), "OffsetX"/"OffsetY" (A), "Rotation" (deg);
            may be empty.
        """
        settings = {}
        try:
            settings = dict(self.runner._scan_settings(None))
        except Exception:
            settings = {}
        if settings.get("RangeX") is not None and settings.get("RangeY") is not None:
            return settings
        latest = self.tip_planner_state.get("last_analysis") if hasattr(self, "tip_planner_state") else None
        if isinstance(latest, dict):
            source = latest.get("settings") or {}
            frame = latest.get("scan_frame") or {}
            merged = dict(settings)
            if source:
                merged.update(source)
            if frame:
                merged.setdefault("OffsetX", frame.get("OffsetX_A"))
                merged.setdefault("OffsetY", frame.get("OffsetY_A"))
                merged.setdefault("RangeX", frame.get("RangeX_A"))
                merged.setdefault("RangeY", frame.get("RangeY_A"))
                merged.setdefault("Rotation", frame.get("Rotation_deg"))
            return merged
        return settings

    def world_to_current_local_scan_A(self, world_x_A, world_y_A, settings):
        """Convert world coordinates to local scan-frame coordinates for the given scan settings.

        Args:
            world_x_A (float): world X in A.
            world_y_A (float): world Y in A.
            settings (dict): scan settings (OffsetX/Y in A, Rotation in deg, ...), see ScanGeometry.from_settings.

        Returns:
            tuple[float, float]: (local x in A, local y in A).
        """
        local = ScanGeometry.from_settings(settings).world_to_local(world_x_A, world_y_A)
        return float(local.x_A), float(local.y_A)

    def cluster_live_xy_hazard_points(self, points, panel_px=180.0, threshold_px=18.0):
        """Greedily cluster hazard markers in panel pixel space and draw outlines around clusters of >= 2.

        Args:
            points (list[dict]): markers with "left_pct" and "top_pct" (float, % of panel) and "hazard" (dict).
            panel_px (float, optional): panel size in px. Defaults to 180.0.
            threshold_px (float, optional): cluster join distance in px. Defaults to 18.0.

        Returns:
            tuple: (str: HTML outline divs joined by newlines, int: number of outlines).
        """
        clusters = []
        for point in points:
            px = float(point["left_pct"]) * panel_px / 100.0
            py = float(point["top_pct"]) * panel_px / 100.0
            assigned = False
            for cluster in clusters:
                cx = cluster["sum_px"] / cluster["weight"]
                cy = cluster["sum_py"] / cluster["weight"]
                if float(np.hypot(px - cx, py - cy)) <= threshold_px:
                    cluster["points"].append(point)
                    cluster["sum_px"] += px
                    cluster["sum_py"] += py
                    cluster["weight"] += 1.0
                    assigned = True
                    break
            if not assigned:
                clusters.append({
                    "points": [point],
                    "sum_px": px,
                    "sum_py": py,
                    "weight": 1.0,
                })
        outlines = []
        for cluster in clusters:
            if len(cluster["points"]) < 2:
                continue
            xs = [float(item["left_pct"]) for item in cluster["points"]]
            ys = [float(item["top_pct"]) for item in cluster["points"]]
            pad_pct = max(5.0, 100.0 * threshold_px / panel_px * 0.55)
            left = max(0.0, min(xs) - pad_pct)
            right = min(100.0, max(xs) + pad_pct)
            top = max(0.0, min(ys) - pad_pct)
            bottom = min(100.0, max(ys) + pad_pct)
            outlines.append(
                "<div title=\"clustered known large hazard region, {} marks\" "
                "style=\"position:absolute;left:{:.3f}%;top:{:.3f}%;"
                "width:{:.3f}%;height:{:.3f}%;border:2px solid #c62828;"
                "border-radius:999px;background:rgba(198,40,40,.08);"
                "box-sizing:border-box;pointer-events:none\"></div>".format(
                    len(cluster["points"]),
                    left,
                    top,
                    max(2.0, right - left),
                    max(2.0, bottom - top),
                )
            )
        return "\n".join(outlines), len(outlines)

    def fallback_scan_frame_hazard_voltage(self, local_x, local_y, settings, limit):
        """Map a local scan position to a nominal +/-limit display scale using the scan half-ranges.

        Args:
            local_x (float): local scan X in A.
            local_y (float): local scan Y in A.
            settings (dict): scan settings with "RangeX"/"RangeY" in A.
            limit (float): display limit (e.g. controller V) corresponding to the half range.

        Returns:
            tuple: (float | None, float | None) scaled X and Y; (None, None) if ranges are missing.
        """
        try:
            range_x = max(abs(float(settings.get("RangeX"))), 1e-9)
            range_y = max(abs(float(settings.get("RangeY"))), 1e-9)
        except Exception:
            return None, None
        return (
            float(local_x) / (0.5 * range_x) * float(limit),
            float(local_y) / (0.5 * range_y) * float(limit),
        )

    def live_xy_hazard_overlay(self, values, half_range_A, include_memory_file=True):
        """Build HTML hazard markers (red x) and cluster outlines for the live XY panel.

        Hazards are plotted in world/controller A; those outside +/-half_range_A are not drawn.

        Args:
            values (dict): live monitor values (unused, kept for signature compatibility).
            half_range_A (float): panel half range in A.
            include_memory_file (bool, optional): include landscape_memory.json hazards. Defaults to True.

        Returns:
            tuple: (str: overlay HTML, str: note text with visible/total/outline counts or an error note).
        """
        try:
            half_range_A = max(abs(float(half_range_A)), 1e-9)
            hazards = self.known_large_hazards_for_live_xy(
                include_memory_file=include_memory_file,
            )
            markers = []
            marker_points = []
            plotted_samples = []
            visible = 0
            projected = 0
            for idx, hazard in enumerate(hazards, start=1):
                world_x = float(hazard["world_x_A"])
                world_y = float(hazard["world_y_A"])
                if not (np.isfinite(world_x) and np.isfinite(world_y)):
                    continue
                local_x = hazard.get("local_scan_x_A")
                local_y = hazard.get("local_scan_y_A")
                if local_x is None:
                    local_x = hazard.get("ScanX_A")
                if local_y is None:
                    local_y = hazard.get("ScanY_A")
                try:
                    plot_x = float(world_x)
                    plot_y = float(world_y)
                except Exception:
                    continue
                if not (np.isfinite(plot_x) and np.isfinite(plot_y)):
                    continue
                projected += 1
                if abs(plot_x) > half_range_A or abs(plot_y) > half_range_A:
                    continue
                visible += 1
                if len(plotted_samples) < 3:
                    plotted_samples.append(
                        "({:.4g},{:.4g})".format(plot_x, plot_y)
                    )
                left = 50.0 + 50.0 * max(-1.0, min(1.0, plot_x / half_range_A))
                top = 50.0 - 50.0 * max(-1.0, min(1.0, plot_y / half_range_A))
                title = (
                    "known large hazard #{idx}: world/controller=({wx:.4g}, {wy:.4g}) A; "
                    "scan-local=({lx}, {ly}) A"
                ).format(
                    idx=idx,
                    lx="{:.4g}".format(float(local_x)) if local_x is not None else "n/a",
                    ly="{:.4g}".format(float(local_y)) if local_y is not None else "n/a",
                    wx=world_x,
                    wy=world_y,
                )
                marker_points.append(
                    {
                        "left_pct": left,
                        "top_pct": top,
                        "hazard": hazard,
                    }
                )
                markers.append(
                    "<div title=\"{title}\" style=\"position:absolute;left:{left:.3f}%;top:{top:.3f}%;"
                    "width:9px;height:9px;margin-left:-4.5px;margin-top:-4.5px;"
                    "pointer-events:none;opacity:.9\">"
                    "<span style=\"position:absolute;left:4px;top:-1px;width:1.5px;height:11px;"
                    "background:#c62828;transform:rotate(45deg);box-shadow:0 0 0 1px white\"></span>"
                    "<span style=\"position:absolute;left:4px;top:-1px;width:1.5px;height:11px;"
                    "background:#c62828;transform:rotate(-45deg);box-shadow:0 0 0 1px white\"></span>"
                    "</div>".format(
                        title=html.escape(title),
                        left=left,
                        top=top,
                    )
                )
            outlines, outline_count = self.cluster_live_xy_hazard_points(marker_points)
            note = (
                "Known large hazards visible: {} / {}; projected in world/controller Angstrom coordinates: {}; "
                "outlined regions: {}; sample plotted world A: {}; scan-local X/Y remains available in tooltips and scan-image overlays."
            ).format(
                visible,
                len(hazards),
                projected,
                outline_count,
                ", ".join(plotted_samples) if plotted_samples else "none",
            )
            return "\n".join([outlines] + markers), note
        except Exception as exc:
            return "", "Hazard overlay unavailable: {}: {}".format(type(exc).__name__, exc)

    def xy_position_html(self, values, raw_limit_V=10.0):
        """Render the live XY controller/world position panel (crosshair plus hazard overlay) as HTML.

        Args:
            values (dict): live values with "x_monitor_A"/"y_monitor_A" (A), "x_monitor_V"/"y_monitor_V" (V) and
                "xy_monitor_A_source" (str).
            raw_limit_V (float, optional): unused; the scale comes from configured gauge limits. Defaults to 10.0.

        Returns:
            str: HTML snippet.
        """
        half_ranges = self.live_scan_half_ranges_A()
        x_limit = self.live_monitor_axis_limit_A(values, "x", half_ranges["x_half_A"])
        y_limit = self.live_monitor_axis_limit_A(values, "y", half_ranges["y_half_A"])
        half_range_A = max(float(x_limit), float(y_limit), 1e-9)
        try:
            x = float(values.get("x_monitor_A"))
            y = float(values.get("y_monitor_A"))
            finite = np.isfinite(x) and np.isfinite(y)
        except Exception:
            x = 0.0
            y = 0.0
            finite = False
        xpct = 50.0 + 50.0 * max(-1.0, min(1.0, x / half_range_A))
        ypct = 50.0 - 50.0 * max(-1.0, min(1.0, y / half_range_A))
        color = "#1b7f3a" if finite else "#777"
        hazard_overlay, hazard_note = self.live_xy_hazard_overlay(values, half_range_A)
        gains = self.instrument_gains_cache.get("values") or {}
        gain_note = self.instrument_gains_cache.get("error")
        scale_note = (
            "scale from configured +/- controller voltage limit converted with AVxyz"
        )
        return """
<div style="border:1px solid #d0d0d0;border-radius:6px;padding:10px;background:#fff;margin-top:10px">
  <div style="font-weight:700;margin-bottom:6px">Live XY Controller/World Position</div>
  <div style="font-size:12px;color:#555;margin-bottom:8px">
    Crosshair uses raw X/Y controller Volts from the fast SHM
    <code>rt_query_xyz()</code> monitor, converted by
    <code>A = Vmonitor * AVxyz</code>.
    Plot scale is +/-{half_range} A ({scale_note}).
  </div>
  <div style="display:grid;grid-template-columns:190px 1fr;gap:12px;align-items:center">
    <div style="font-variant-numeric:tabular-nums;font-size:13px">
      X controller/world: {x_A_text} A<br>
      Y controller/world: {y_A_text} A<br>
      X raw: {x_V_text} V<br>
      Y raw: {y_V_text} V<br>
      XY source: {xy_source}<br>
      AVX/VX: {avx_text} / {vx_text}<br>
      AVY/VY: {avy_text} / {vy_text}<br>
      <span style="color:#c62828">red x/outline: known large hazards</span>
    </div>
    <div style="position:relative;width:180px;height:180px;background:#f7f7f7;border:1px solid #aaa">
      <div style="position:absolute;left:50%;top:0;width:1px;height:100%;background:#bbb"></div>
      <div style="position:absolute;left:0;top:50%;width:100%;height:1px;background:#bbb"></div>
      <div style="position:absolute;left:4px;bottom:3px;font-size:10px;color:#777">-{half_range_short} A</div>
      <div style="position:absolute;right:4px;bottom:3px;font-size:10px;color:#777">+{half_range_short} A</div>
      {hazard_overlay}
      <div style="position:absolute;left:{xpct:.3f}%;top:{ypct:.3f}%;width:12px;height:12px;margin-left:-6px;margin-top:-6px;border-radius:50%;background:{color};box-shadow:0 0 0 2px white,0 0 0 3px #444"></div>
      <div style="position:absolute;left:4px;top:3px;font-size:10px;color:#555">+Y</div>
      <div style="position:absolute;right:4px;top:84px;font-size:10px;color:#555">+X</div>
    </div>
  </div>
  <div style="font-size:11px;color:#666;margin-top:8px">{hazard_note}</div>
</div>
""".format(
            half_range=self.fmt6(half_range_A),
            half_range_short=self.fmt6(half_range_A),
            scale_note=html.escape(scale_note),
            x_A_text=self.fmt6(values.get("x_monitor_A")),
            y_A_text=self.fmt6(values.get("y_monitor_A")),
            x_V_text=self.fmt6(values.get("x_monitor_V")),
            y_V_text=self.fmt6(values.get("y_monitor_V")),
            xy_source=html.escape(str(values.get("xy_monitor_A_source") or "n/a")),
            avx_text=self.fmt6(gains.get("X_A_to_V")),
            vx_text=self.fmt6(gains.get("X_amplifier_gain")),
            avy_text=self.fmt6(gains.get("Y_A_to_V")),
            vy_text=self.fmt6(gains.get("Y_amplifier_gain")),
            xpct=xpct,
            ypct=ypct,
            color=color,
            hazard_overlay=hazard_overlay,
            hazard_note=html.escape(
                "{}{}".format(
                    hazard_note,
                    " Instrument gain readback unavailable: {}.".format(gain_note)
                    if gain_note else "",
                )
            ),
        )

    def live_monitor_html(self, values, gains):
        """Render the full live monitor (gauges for X/Y/Z A, bias V, current nA, GVP U V, PAC ampl mV,
        PAC dFreq Hz plus the XY panel) as HTML.

        Args:
            values (dict): live values as produced by read_fast_live_dashboard ({} renders empty gauges).
            gains (dict): external amplifier gains {"x", "y", "z"} (unused in the rendering).

        Returns:
            str: HTML snippet.
        """
        x_label = "X local"
        y_label = "Y local"
        z_label = "Z local"
        gauge_limits = self.gui_default("live_readouts.gauge_limits", {})
        half_ranges = self.live_scan_half_ranges_A()
        x_limit_A = self.live_monitor_axis_limit_A(values, "x", half_ranges["x_half_A"])
        y_limit_A = self.live_monitor_axis_limit_A(values, "y", half_ranges["y_half_A"])
        z_limit_A = self.z_local_gauge_limit_A(values, gauge_limits)
        rows = [
            self.gauge_row(x_label, values.get("x_monitor_A"), "A", x_limit_A, bipolar=True),
            self.gauge_row(y_label, values.get("y_monitor_A"), "A", y_limit_A, bipolar=True),
            self.gauge_row(z_label, values.get("z_monitor_A"), "A", z_limit_A, bipolar=True),
            self.gauge_row("Bias", values.get("bias_V"), "V", gauge_limits.get("bias_V", 5.0), bipolar=True),
            self.gauge_row("Current", values.get("current_nA"), "nA", gauge_limits.get("current_nA", 0.1), bipolar=True),
            self.gauge_row("GVP U", values.get("gvp_u_V"), "V", gauge_limits.get("gvp_u_V", 5.0), bipolar=True),
            self.gauge_row("PAC ampl", values.get("pac_ampl_mV"), "mV", gauge_limits.get("pac_ampl_mV", 10.0), bipolar=True),
            self.gauge_row("PAC dFreq", values.get("pac_dfreq_Hz"), "Hz", gauge_limits.get("pac_dfreq_Hz", 20.0), bipolar=True),
        ]
        xy_panel = self.xy_position_html(values)
        return """
<div style="border:1px solid #d0d0d0;border-radius:6px;padding:10px;background:#fafafa">
  <div style="font-weight:700;margin-bottom:6px">Live Microscope Monitor</div>
  <div style="font-size:12px;color:#555;margin-bottom:8px">
    X/Y/Z use raw controller Volts from the fast SHM
    <code>rt_query_xyz()</code> monitor, converted with
    <code>gxsm.get_instrument_gains()</code>.
    Raw controller Volts and effective piezo Volts remain in the JSON report.
    X/Y/Z local gauge ranges use fixed configured controller-voltage limits,
    default +/-5 V, converted with AVxyz. AVxyz already includes the active
    instrument gains.
    Bias/current/GVP/PAC values are from <code>rt_query_rpspmc()</code>.
    Numbers use 6 significant digits.
  </div>
  {rows}
  {xy_panel}
</div>
""".format(rows="\n".join(rows), xy_panel=xy_panel)

    def live_monitor_fast_html(self, values, gains):
        """Render the lightweight 5 Hz live monitor HTML (gauges plus 240 px XY panel, in-memory hazards only).

        X/Y/Z gauge limits are max(A/V scale * live_readouts.max_controller_voltage_V, configured A limit).

        Args:
            values (dict): values with "x/y/z_monitor_A" (A), "bias_V" (V), "current_nA" (nA), "gvp_u_V" (V),
                "pac_ampl_mV" (mV), "pac_dfreq_Hz" (Hz).
            gains (dict): external amplifier gains {"x", "y", "z"} (unused in the rendering).

        Returns:
            str: HTML snippet.
        """
        gauge_limits = self.gui_default("live_readouts.gauge_limits", {})
        controller_limit_V = abs(float(self.gui_default("live_readouts.max_controller_voltage_V", 5.0)))
        x_limit_A = max(
            abs(float(self.axis_A_per_controller_V("X") or 0.0)) * controller_limit_V,
            abs(float(gauge_limits.get("x_monitor_A", 1000.0) or 1000.0)),
            1e-9,
        )
        y_limit_A = max(
            abs(float(self.axis_A_per_controller_V("Y") or 0.0)) * controller_limit_V,
            abs(float(gauge_limits.get("y_monitor_A", 1000.0) or 1000.0)),
            1e-9,
        )
        z_limit_A = max(
            abs(float(self.axis_A_per_controller_V("Z") or 0.0)) * controller_limit_V,
            abs(float(gauge_limits.get("z_monitor_A", 1000.0) or 1000.0)),
            1e-9,
        )
        rows = [
            self.gauge_row("X local", values.get("x_monitor_A"), "A", x_limit_A, bipolar=True),
            self.gauge_row("Y local", values.get("y_monitor_A"), "A", y_limit_A, bipolar=True),
            self.gauge_row("Z local", values.get("z_monitor_A"), "A", z_limit_A, bipolar=True),
            self.gauge_row("Bias", values.get("bias_V"), "V", gauge_limits.get("bias_V", 5.0), bipolar=True),
            self.gauge_row("Current", values.get("current_nA"), "nA", gauge_limits.get("current_nA", 0.1), bipolar=True),
            self.gauge_row("GVP U", values.get("gvp_u_V"), "V", gauge_limits.get("gvp_u_V", 5.0), bipolar=True),
            self.gauge_row("PAC ampl", values.get("pac_ampl_mV"), "mV", gauge_limits.get("pac_ampl_mV", 10.0), bipolar=True),
            self.gauge_row("PAC dFreq", values.get("pac_dfreq_Hz"), "Hz", gauge_limits.get("pac_dfreq_Hz", 20.0), bipolar=True),
        ]
        try:
            x = float(values.get("x_monitor_A"))
            y = float(values.get("y_monitor_A"))
            finite_xy = np.isfinite(x) and np.isfinite(y)
        except Exception:
            x = 0.0
            y = 0.0
            finite_xy = False
        half_range_A = max(float(x_limit_A), float(y_limit_A), 1e-9)
        xpct = 50.0 + 50.0 * max(-1.0, min(1.0, x / half_range_A))
        ypct = 50.0 - 50.0 * max(-1.0, min(1.0, y / half_range_A))
        dot_color = "#1b7f3a" if finite_xy else "#777"
        hazard_overlay, hazard_note = self.live_xy_hazard_overlay(
            values,
            half_range_A,
            include_memory_file=False,
        )
        xy_panel = """
<div style="position:relative;width:240px;height:240px;background:#f7f7f7;border:1px solid #aaa;margin-top:6px">
  <div style="position:absolute;left:50%;top:0;width:1px;height:100%;background:#bbb"></div>
  <div style="position:absolute;left:0;top:50%;width:100%;height:1px;background:#bbb"></div>
  {hazard_overlay}
  <div style="position:absolute;left:{xpct:.3f}%;top:{ypct:.3f}%;width:14px;height:14px;margin-left:-7px;margin-top:-7px;border-radius:50%;background:{dot_color};box-shadow:0 0 0 2px white,0 0 0 3px #444"></div>
  <div style="position:absolute;left:6px;top:4px;font-size:11px;color:#555">+Y</div>
  <div style="position:absolute;right:6px;top:116px;font-size:11px;color:#555">+X</div>
</div>
""".format(
            hazard_overlay=hazard_overlay,
            xpct=xpct,
            ypct=ypct,
            dot_color=dot_color,
        )
        return """
<div style="border:1px solid #d0d0d0;border-radius:6px;padding:10px;background:#fafafa">
  <div style="font-weight:700;margin-bottom:6px">Live Microscope Monitor</div>
  <div style="font-size:12px;color:#555;margin-bottom:8px">
    Fast read-only SHM monitor: <code>rt_query_xyz()</code> and
    <code>rt_query_rpspmc()</code>. The 5 Hz timer intentionally skips JSON,
    dconf reads, GVP monitor reads, calibration fitting, and disk-backed
    hazard history. Red marks use only the latest in-memory planner analysis.
  </div>
  <div style="display:grid;grid-template-columns:minmax(420px,1fr) 270px;gap:14px;align-items:start">
    <div>{rows}</div>
    <div style="align-self:start">
      <div style="font-size:12px;font-weight:600">XY controller/world</div>
      {xy_panel}
      <div style="font-size:11px;color:#666;margin-top:5px">scale +/-{half_range} A</div>
      <div style="font-size:10px;color:#666;margin-top:4px">{hazard_note}</div>
    </div>
  </div>
</div>
""".format(
            rows="\n".join(rows),
            xy_panel=xy_panel,
            half_range=self.fmt6(half_range_A),
            hazard_note=html.escape(hazard_note),
        )

    def xyz_monitor_position_context(self, monitor):
        """Estimate world position context for raw XYZ monitor volts from gxsm Offset + Scan settings.

        Args:
            monitor (Sequence[float] | None): [X, Y, Z] monitor values in controller V.

        Returns:
            dict: "note" (str), "gxsm_position_A" (dict: world_x/y_A_approx, offset_x/y_A, scan_x/y_A in A,
            rotation_deg), "instant_scale_estimate_A_per_V" (dict x/y in A/V, rough), or "position_context_error".
        """
        context = {
            "note": (
                "XYZ monitor values are controller Volts. X/Y Angstrom context "
                "is estimated by comparing OffsetX/Y + ScanX/Y to monitor X/Y."
            )
        }
        try:
            settings = self.runner._scan_settings(None)
            x_A = float(settings.get("OffsetX", 0.0)) + float(settings.get("ScanX", 0.0))
            y_A = float(settings.get("OffsetY", 0.0)) + float(settings.get("ScanY", 0.0))
            context["gxsm_position_A"] = {
                "world_x_A_approx": x_A,
                "world_y_A_approx": y_A,
                "offset_x_A": settings.get("OffsetX"),
                "offset_y_A": settings.get("OffsetY"),
                "scan_x_A": settings.get("ScanX"),
                "scan_y_A": settings.get("ScanY"),
                "rotation_deg": settings.get("Rotation"),
            }
            if monitor and len(monitor) >= 2:
                vx = float(monitor[0])
                vy = float(monitor[1])
                context["instant_scale_estimate_A_per_V"] = {
                    "x": None if abs(vx) < 1e-12 else x_A / vx,
                    "y": None if abs(vy) < 1e-12 else y_A / vy,
                    "caution": (
                        "Instant ratio is only a rough estimate unless the "
                        "monitor zero/origin and configured piezo scale are known."
                    ),
                }
        except Exception as exc:
            context["position_context_error"] = str(exc)
        return context

    def read_rpspmc_monitor(self):
        """Gradio handler: read the RPSPMC monitor (bias, current, GVP, PAC).

        Returns:
            dict: JSON-safe monitor dict (e.g. "bias" V, "current" nA, "gvp", "pac", "time"), or
            {"error", "traceback"}.
        """
        try:
            return self.jsonable(self.runner.read_rpspmc_monitor())
        except Exception as exc:
            return {"error": str(exc), "traceback": traceback.format_exc()}

    def sample_dfrequency(self, count, delay_s):
        """Gradio handler: sample the PAC dFreq (frequency shift) repeatedly via the activity controller.

        Args:
            count (int | float): number of samples.
            delay_s (float): delay between samples in s.

        Returns:
            dict: JSON-safe sampling report (dFreq values in Hz and statistics), or {"error", "traceback"}.
        """
        try:
            report = self.activity.sample_dfrequency(
                count=int(count),
                delay_s=float(delay_s),
            )
            return self.jsonable(report)
        except Exception as exc:
            return {"error": str(exc), "traceback": traceback.format_exc()}

    def require_level3_confirmation(self, confirm_text, arm, action_name):
        """Gate for Level-3 actions: control level 3, arm checkbox and the exact "level3_extra_confirmation" phrase.

        Args:
            confirm_text (str): text typed by the operator.
            arm (bool): Level-3 arm checkbox value.
            action_name (str): action description for the messages.

        Returns:
            dict | None: None if allowed, otherwise a blocked/cancelled dict (see require_control_level,
            require_arm) or {"cancelled": "Type '<phrase>' to <action_name>."}.
        """
        blocked = self.require_control_level(3, action_name)
        if blocked:
            return blocked
        cancelled = self.require_arm(arm, action_name)
        if cancelled:
            return cancelled
        phrase = self.safety_limits()["level3_extra_confirmation"]
        if str(confirm_text).strip() != phrase:
            return {"cancelled": "Type '{}' to {}.".format(phrase, action_name)}
        return None

    def require_level3_large_motion_confirmation(self, confirm_text, arm, action_name):
        """Gate for large Level-3 coarse motion: level 3, arm and the "level3_large_motion_confirmation" phrase.

        Args:
            confirm_text (str): text typed by the operator.
            arm (bool): Level-3 arm checkbox value.
            action_name (str): action description for the messages.

        Returns:
            dict | None: None if allowed, otherwise a blocked/cancelled dict.
        """
        blocked = self.require_control_level(3, action_name)
        if blocked:
            return blocked
        cancelled = self.require_arm(arm, action_name)
        if cancelled:
            return cancelled
        phrase = self.safety_limits()["level3_large_motion_confirmation"]
        if str(confirm_text).strip() != phrase:
            return {"cancelled": "Type '{}' to {}.".format(phrase, action_name)}
        return None

    def level3_telemetry(self):
        """Gradio handler: read Level-3 (THV coarse controller) telemetry, read-only.

        Returns:
            dict: JSON-safe telemetry, or {"error", "traceback"}.
        """
        try:
            return self.jsonable(self.level3.telemetry())
        except Exception as exc:
            return {"error": str(exc), "traceback": traceback.format_exc()}

    def level3_emergency_stop_coarse_motion(self):
        """Gradio handler: emergency stop of all coarse motion (no gate, always allowed).

        Returns:
            dict: JSON-safe action record, or {"error", "traceback"}.
        """
        try:
            rec = self.level3.emergency_stop_coarse_motion()
            return self.jsonable(rec.__dict__)
        except Exception as exc:
            return {"error": str(exc), "traceback": traceback.format_exc()}

    def level3_set_script_control(self, enabled, confirm_text, arm):
        """Gradio handler: enable/disable THV script control (Level-3 gated).

        Args:
            enabled (bool): True to enable script control.
            confirm_text (str): Level-3 confirmation phrase typed by the operator.
            arm (bool): Level-3 arm checkbox.

        Returns:
            dict: JSON-safe action record, a blocked/cancelled dict, or {"error", "traceback"}.
        """
        blocked = self.require_level3_confirmation(
            confirm_text,
            arm,
            "set script-control",
        )
        if blocked:
            return blocked
        try:
            rec = self.level3.set_script_control(bool(enabled))
            return self.jsonable(rec.__dict__)
        except Exception as exc:
            return {"error": str(exc), "traceback": traceback.format_exc()}

    def level3_coarse_z_down(self, burstcount, confirm_text, arm):
        """Gradio handler: coarse Z move towards the sample (direction -1) with configured period/voltage limits.

        Uses safety limits level3_z_down_period_s (s), level3_z_down_voltage_V (V), level3_z_down_max_burstcount and
        level3_z_down_max_voltage_V (V).

        Args:
            burstcount (int | float): number of coarse step bursts.
            confirm_text (str): Level-3 confirmation phrase typed by the operator.
            arm (bool): Level-3 arm checkbox.

        Returns:
            dict: JSON-safe action record, a blocked/cancelled dict, or {"error", "traceback"}.
        """
        blocked = self.require_level3_confirmation(
            confirm_text,
            arm,
            "execute coarse Z down",
        )
        if blocked:
            return blocked
        try:
            rec = self.level3.coarse_move(
                "Z",
                -1,
                int(burstcount),
                period_s=float(self.safety_limits()["level3_z_down_period_s"]),
                voltage_V=float(self.safety_limits()["level3_z_down_voltage_V"]),
                max_burstcount=int(self.safety_limits()["level3_z_down_max_burstcount"]),
                max_voltage_V=float(self.safety_limits()["level3_z_down_max_voltage_V"]),
            )
            return self.jsonable(rec.__dict__)
        except Exception as exc:
            return {"error": str(exc), "traceback": traceback.format_exc()}

    def level3_coarse_move(
        self,
        channel,
        direction,
        burstcount,
        period_s,
        voltage_V,
        confirm_text,
        arm,
    ):
        """Gradio handler: THV coarse move on one axis (Level-3 gated, limits enforced).

        Args:
            channel (str): axis "X", "Y" or "Z" (case-insensitive).
            direction (str): "+..." or "-..." (only a leading "-" matters).
            burstcount (int | float): number of bursts, limited by level3_max_coarse_burstcount.
            period_s (float): step period in s, must be inside level3_coarse_period_s_range.
            voltage_V (float): step voltage in V, limited by level3_max_coarse_voltage_V.
            confirm_text (str): Level-3 confirmation phrase typed by the operator.
            arm (bool): Level-3 arm checkbox.

        Returns:
            dict: JSON-safe action record, a blocked/cancelled dict, or {"error", "traceback"} (also for
            validation errors).
        """
        blocked = self.require_level3_confirmation(
            confirm_text,
            arm,
            "execute THV coarse move",
        )
        if blocked:
            return blocked
        try:
            channel = str(channel).upper()
            if channel not in ("X", "Y", "Z"):
                raise ValueError("Channel must be X, Y, or Z.")
            direction_text = str(direction).strip()
            direction_value = -1 if direction_text.startswith("-") else 1
            limits = self.safety_limits()
            period_min, period_max = limits["level3_coarse_period_s_range"]
            if not (float(period_min) <= float(period_s) <= float(period_max)):
                raise ValueError(
                    "Coarse period must be within {}..{} s.".format(
                        period_min,
                        period_max,
                    )
                )
            rec = self.level3.coarse_move(
                channel,
                direction_value,
                int(burstcount),
                period_s=float(period_s),
                voltage_V=float(voltage_V),
                max_burstcount=limits["level3_max_coarse_burstcount"],
                max_voltage_V=limits["level3_max_coarse_voltage_V"],
            )
            return self.jsonable(rec.__dict__)
        except Exception as exc:
            return {"error": str(exc), "traceback": traceback.format_exc()}

    def level3_large_coarse_move(
        self,
        channel,
        direction,
        burstcount,
        voltage_V,
        confirm_text,
        arm,
    ):
        """Gradio handler: large THV coarse move (fixed 0.5 s period), gated by the large-motion confirmation.

        Args:
            channel (str): axis "X", "Y" or "Z" (case-insensitive).
            direction (str): "+..." or "-..." (only a leading "-" matters).
            burstcount (int | float): number of bursts, limited by level3_max_large_coarse_burstcount.
            voltage_V (float): step voltage in V, limited by level3_max_coarse_voltage_V.
            confirm_text (str): large-motion confirmation phrase typed by the operator.
            arm (bool): Level-3 arm checkbox.

        Returns:
            dict: JSON-safe action record, a blocked/cancelled dict, or {"error", "traceback"}.
        """
        blocked = self.require_level3_large_motion_confirmation(
            confirm_text,
            arm,
            "execute large THV coarse move",
        )
        if blocked:
            return blocked
        try:
            channel = str(channel).upper()
            if channel not in ("X", "Y", "Z"):
                raise ValueError("Channel must be X, Y, or Z.")
            direction_text = str(direction).strip()
            direction_value = -1 if direction_text.startswith("-") else 1
            limits = self.safety_limits()
            rec = self.level3.coarse_move(
                channel,
                direction_value,
                int(burstcount),
                period_s=0.5,
                voltage_V=float(voltage_V),
                max_burstcount=limits["level3_max_large_coarse_burstcount"],
                max_voltage_V=limits["level3_max_coarse_voltage_V"],
            )
            return self.jsonable(rec.__dict__)
        except Exception as exc:
            return {"error": str(exc), "traceback": traceback.format_exc()}

    def level3_auto_approach(
        self,
        current_nA,
        coarse_steps_per_cycle,
        max_total_steps,
        max_abs_dFreq_Hz,
        check_timeout_s,
        confirm_text,
        arm,
    ):
        """Gradio handler: protected auto approach (coarse steps + feedback checks), Level-3 gated.

        Output files use the prefix <output_dir>/gui_level3_auto_approach.

        Args:
            current_nA (float): approach current setpoint in nA.
            coarse_steps_per_cycle (int | float): coarse steps per approach cycle.
            max_total_steps (int | float): total step budget, <= level3_max_auto_approach_steps.
            max_abs_dFreq_Hz (float): abort threshold for |dFreq| in Hz, <= level3_max_abs_dFreq_Hz.
            check_timeout_s (float): per-cycle check timeout in s.
            confirm_text (str): Level-3 confirmation phrase typed by the operator.
            arm (bool): Level-3 arm checkbox.

        Returns:
            dict: JSON-safe approach record, a blocked/cancelled dict, or {"error", "traceback"} (also for limit
            violations).
        """
        blocked = self.require_level3_confirmation(
            confirm_text,
            arm,
            "execute protected auto approach",
        )
        if blocked:
            return blocked
        try:
            max_steps_limit = self.safety_limits()["level3_max_auto_approach_steps"]
            df_limit = self.safety_limits()["level3_max_abs_dFreq_Hz"]
            if int(max_total_steps) > int(max_steps_limit):
                raise ValueError(
                    "max_total_steps exceeds Level-3 GUI limit {}.".format(
                        max_steps_limit,
                    )
                )
            if float(max_abs_dFreq_Hz) > float(df_limit):
                raise ValueError(
                    "max_abs_dFreq_Hz exceeds Level-3 GUI limit {}.".format(
                        df_limit,
                    )
                )
            prefix = self.output_dir / "gui_level3_auto_approach"
            rec = self.level3.run_auto_approach(
                current_nA=float(current_nA),
                coarse_steps_per_cycle=int(coarse_steps_per_cycle),
                max_total_steps=int(max_total_steps),
                max_abs_dFreq_Hz=float(max_abs_dFreq_Hz),
                check_timeout_s=float(check_timeout_s),
                output_prefix=str(prefix),
            )
            return self.jsonable(rec.__dict__)
        except Exception as exc:
            return {"error": str(exc), "traceback": traceback.format_exc()}

    def start_scan(self, arm):
        """Start the gxsm scan (Level 1 + arm, under the operation gate).

        Args:
            arm (bool): arm checkbox value.

        Returns:
            dict: JSON-safe action record, a blocked/cancelled/busy dict, or {"error", "traceback"}.
        """
        blocked = self.require_control_level(1, "start scan")
        if blocked:
            return blocked
        cancelled = self.require_arm(arm, "start scan")
        if cancelled:
            return cancelled
        return self.run_microscope_operation(
            "start scan",
            lambda: self._start_scan_unlocked(),
        )

    def _start_scan_unlocked(self):
        """Send gxsm "startscan" without gates (caller holds the operation gate).

        Returns:
            dict: JSON-safe action record, or {"error", "traceback"}.
        """
        try:
            rec = self.runner.call_gxsm("startscan", name="start_scan")
            return self.jsonable(rec.__dict__)
        except Exception as exc:
            return {"error": str(exc), "traceback": traceback.format_exc()}

    def stop_scan(self, arm):
        """Stop the gxsm scan (Level 1 + arm, under the operation gate).

        Args:
            arm (bool): arm checkbox value.

        Returns:
            dict: JSON-safe action record, a blocked/cancelled/busy dict, or {"error", "traceback"}.
        """
        blocked = self.require_control_level(1, "stop scan")
        if blocked:
            return blocked
        cancelled = self.require_arm(arm, "stop scan")
        if cancelled:
            return cancelled
        return self.run_microscope_operation(
            "stop scan",
            lambda: self._stop_scan_unlocked(),
        )

    def _stop_scan_unlocked(self):
        """Send gxsm "stopscan" without gates (caller holds the operation gate).

        Returns:
            dict: JSON-safe action record, or {"error", "traceback"}.
        """
        try:
            rec = self.runner.call_gxsm("stopscan", name="stop_scan")
            return self.jsonable(rec.__dict__)
        except Exception as exc:
            return {"error": str(exc), "traceback": traceback.format_exc()}

    def restart_scan(self, arm):
        """Restart the scan: stop, wait, AutoSave check, start (Level 1 + arm, under the operation gate).

        Args:
            arm (bool): arm checkbox value.

        Returns:
            dict: result of _restart_scan_unlocked, or a blocked/cancelled/busy dict.
        """
        blocked = self.require_control_level(1, "restart scan")
        if blocked:
            return blocked
        cancelled = self.require_arm(arm, "restart scan")
        if cancelled:
            return cancelled
        return self.run_microscope_operation(
            "restart scan",
            lambda: self._restart_scan_unlocked(),
        )

    def read_autosave_check_status_unlocked(self):
        """Query the gxsm AutoSave check-button state, trying the configured GETCHECK actions in order.

        Returns:
            dict: "status" (Any, gxsm reply or None), "action" (str | None, action that worked), "tried_actions"
            (list), optional "note" (str); {"dry_run": True, ...} in dry-run mode.
        """
        actions = self.controller_default(
            "scan_restart.autosave_check_actions",
            ["GETCHECK-AutoSave", "GETCHECK-autosave", "GETCHECK-AUTOSAVE"],
        )
        tried = []
        if self.runner.dry_run:
            return {
                "dry_run": True,
                "status": None,
                "action": None,
                "tried_actions": list(actions),
            }
        gxsm = self.runner.connect()
        for action in actions:
            try:
                value = gxsm.action(str(action))
                return {
                    "status": value,
                    "action": str(action),
                    "tried_actions": tried + [str(action)],
                }
            except Exception as exc:
                tried.append({
                    "action": str(action),
                    "error": "{}: {}".format(type(exc).__name__, exc),
                })
        return {
            "status": None,
            "action": None,
            "tried_actions": tried,
            "note": "No configured AutoSave CHECK action returned successfully.",
        }

    def _restart_scan_unlocked(self):
        """Run stopscan -> wait (scan_restart.autosave_wait_s) -> AutoSave check -> startscan without gates.

        Returns:
            dict: JSON-safe "sequence" (str), "wait_s" (float, s), "stop_scan" (dict), "autosave_check" (dict),
            "start_scan" (dict) and "error" ("stop_scan_failed" | "start_scan_failed") on failure.
        """
        wait_s = float(self.controller_default("scan_restart.autosave_wait_s", 2.0))
        result = {
            "sequence": "stopscan -> wait -> autosave CHECK status -> startscan",
            "wait_s": wait_s,
        }
        stop_result = self._stop_scan_unlocked()
        result["stop_scan"] = stop_result
        if isinstance(stop_result, dict) and stop_result.get("error"):
            result["error"] = "stop_scan_failed"
            return self.jsonable(result)

        if wait_s > 0:
            time.sleep(wait_s)
        result["autosave_check"] = self.read_autosave_check_status_unlocked()

        start_result = self._start_scan_unlocked()
        result["start_scan"] = start_result
        if isinstance(start_result, dict) and start_result.get("error"):
            result["error"] = "start_scan_failed"
        return self.jsonable(result)

    def set_bias(self, bias_V, arm):
        """Set the sample bias (Level 1 + arm, under the operation gate).

        Args:
            bias_V (float): bias in V; |bias| is limited by level1_max_abs_bias_V.
            arm (bool): arm checkbox value.

        Returns:
            dict: JSON-safe action record, a blocked/cancelled/busy dict, or {"error", "traceback"}.
        """
        blocked = self.require_control_level(1, "set bias")
        if blocked:
            return blocked
        cancelled = self.require_arm(arm, "set bias")
        if cancelled:
            return cancelled
        return self.run_microscope_operation(
            "set bias",
            lambda: self._set_bias_unlocked(bias_V),
        )

    def _set_bias_unlocked(self, bias_V):
        """Write the bias without gates (caller holds the operation gate).

        Args:
            bias_V (float): bias in V.

        Returns:
            dict: JSON-safe action record, or {"error", "traceback"}.
        """
        try:
            rec = self.runner.set_live_bias(
                float(bias_V),
                max_abs_auto_V=self.safety_limits()["level1_max_abs_bias_V"],
            )
            return self.jsonable(rec.__dict__)
        except Exception as exc:
            return {"error": str(exc), "traceback": traceback.format_exc()}

    def set_current(self, current, unit, arm):
        """Set the tunneling current setpoint (Level 1 + arm, under the operation gate).

        Args:
            current (float): setpoint value in ``unit``; limited by level1_max_current_nA.
            unit (str): "nA" or "pA".
            arm (bool): arm checkbox value.

        Returns:
            dict: JSON-safe action record, a blocked/cancelled/busy dict, or {"error", "traceback"}.
        """
        blocked = self.require_control_level(1, "set current setpoint")
        if blocked:
            return blocked
        cancelled = self.require_arm(arm, "set current setpoint")
        if cancelled:
            return cancelled
        return self.run_microscope_operation(
            "set current setpoint",
            lambda: self._set_current_unlocked(current, unit),
        )

    def _set_current_unlocked(self, current, unit):
        """Write the current setpoint without gates (caller holds the operation gate).

        Args:
            current (float): setpoint value in ``unit``.
            unit (str): "nA" or "pA".

        Returns:
            dict: JSON-safe action record, or {"error", "traceback"}.
        """
        try:
            rec = self.runner.set_live_current_setpoint(
                float(current),
                unit=unit,
                max_auto_nA=self.safety_limits()["level1_max_current_nA"],
            )
            return self.jsonable(rec.__dict__)
        except Exception as exc:
            return {"error": str(exc), "traceback": traceback.format_exc()}

    def set_scan_speed(self, speed_A_s, range_A, arm):
        """Set the scan speed (Level 1 + arm, under the operation gate).

        Args:
            speed_A_s (float): scan speed in A/s.
            range_A (float): current scan range in A (used by the runner to derive line timing).
            arm (bool): arm checkbox value.

        Returns:
            dict: JSON-safe action record, a blocked/cancelled/busy dict, or {"error", "traceback"}.
        """
        blocked = self.require_control_level(1, "set scan speed")
        if blocked:
            return blocked
        cancelled = self.require_arm(arm, "set scan speed")
        if cancelled:
            return cancelled
        return self.run_microscope_operation(
            "set scan speed",
            lambda: self._set_scan_speed_unlocked(speed_A_s, range_A),
        )

    def _set_scan_speed_unlocked(self, speed_A_s, range_A):
        """Write the scan speed without gates (caller holds the operation gate).

        Args:
            speed_A_s (float): scan speed in A/s.
            range_A (float): scan range in A.

        Returns:
            dict: JSON-safe action record, or {"error", "traceback"}.
        """
        try:
            rec = self.runner.set_live_scan_speed(
                speed_A_per_s=float(speed_A_s),
                range_A=float(range_A),
            )
            return self.jsonable(rec.__dict__)
        except Exception as exc:
            return {"error": str(exc), "traceback": traceback.format_exc()}

    def set_feedback_cp_ci(self, cp_dB, ci_dB, arm):
        """Set the Z feedback CP and CI gains (Level 1 + arm; both within level1_feedback_cp_ci_range_dB).

        Args:
            cp_dB (float): proportional gain in dB (dsp-fbs-cp).
            ci_dB (float): integral gain in dB (dsp-fbs-ci).
            arm (bool): arm checkbox value.

        Returns:
            dict: {"cp": dict, "ci": dict} JSON-safe action records, a blocked/cancelled dict, or
            {"error", "traceback"}.
        """
        blocked = self.require_control_level(1, "set feedback CP/CI")
        if blocked:
            return blocked
        cancelled = self.require_arm(arm, "set feedback CP/CI")
        if cancelled:
            return cancelled
        try:
            limits = self.safety_limits()["level1_feedback_cp_ci_range_dB"]
            cp = float(cp_dB)
            ci = float(ci_dB)
            if not (limits[0] <= cp <= limits[1] and limits[0] <= ci <= limits[1]):
                raise ValueError(
                    "CP/CI must be within {}..{} dB for Level 1.".format(
                        limits[0],
                        limits[1],
                    )
                )
            cp_rec = self.runner.set_parameter("dsp-fbs-cp", cp)
            ci_rec = self.runner.set_parameter("dsp-fbs-ci", ci)
            return {
                "cp": self.jsonable(cp_rec.__dict__),
                "ci": self.jsonable(ci_rec.__dict__),
            }
        except Exception as exc:
            return {"error": str(exc), "traceback": traceback.format_exc()}

    def set_scan_geometry(self, range_A, points, arm):
        """Set a square scan range and point count (Level 1 + arm, within level1_scan_range_A/level1_scan_points).

        Args:
            range_A (float): scan range in A (X and Y).
            points (int | float): points per line (X and Y).
            arm (bool): arm checkbox value.

        Returns:
            dict: JSON-safe action record plus "informative_steps_A" ({"StepsX", "StepsY"} in A = range/(points-1),
            "note"), a blocked/cancelled dict, or {"error", "traceback"}.
        """
        blocked = self.require_control_level(1, "set scan geometry")
        if blocked:
            return blocked
        cancelled = self.require_arm(arm, "set scan geometry")
        if cancelled:
            return cancelled
        try:
            range_A = float(range_A)
            points = int(points)
            range_limits = self.safety_limits()["level1_scan_range_A"]
            point_limits = self.safety_limits()["level1_scan_points"]
            if not (range_limits[0] <= range_A <= range_limits[1]):
                raise ValueError(
                    "Scan range must be within {}..{} A for Level 1.".format(
                        range_limits[0],
                        range_limits[1],
                    )
                )
            if not (point_limits[0] <= points <= point_limits[1]):
                raise ValueError(
                    "Scan points must be within {}..{} for Level 1.".format(
                        point_limits[0],
                        point_limits[1],
                    )
                )
            rec = self.runner.setup_scan_geometry(range_A=range_A, points=points)
            result = self.jsonable(rec.__dict__)
            spacing = None if points <= 1 else range_A / float(points - 1)
            result["informative_steps_A"] = {
                "StepsX": spacing,
                "StepsY": spacing,
                "note": "Scan StepsX/Y are Range/(Points-1) in Angstrom.",
            }
            return result
        except Exception as exc:
            return {"error": str(exc), "traceback": traceback.format_exc()}

    def set_rotation(self, rotation_deg, arm):
        """Set the scan rotation (Level 1 + arm, within level1_rotation_deg).

        Args:
            rotation_deg (float): rotation in deg.
            arm (bool): arm checkbox value.

        Returns:
            dict: JSON-safe action record, a blocked/cancelled dict, or {"error", "traceback"}.
        """
        blocked = self.require_control_level(1, "set scan rotation")
        if blocked:
            return blocked
        cancelled = self.require_arm(arm, "set scan rotation")
        if cancelled:
            return cancelled
        try:
            rotation = float(rotation_deg)
            lo, hi = self.safety_limits()["level1_rotation_deg"]
            if not (float(lo) <= rotation <= float(hi)):
                raise ValueError("Rotation must be within {}..{} degrees for Level 1.".format(lo, hi))
            rec = self.runner.set_parameter("Rotation", rotation)
            return self.jsonable(rec.__dict__)
        except Exception as exc:
            return {"error": str(exc), "traceback": traceback.format_exc()}

    def set_offset_axis(self, axis, offset_A, arm):
        """Set OffsetX or OffsetY (Level 1 + arm).

        Args:
            axis (str): "x" or "y".
            offset_A (float): offset in A (world coordinates).
            arm (bool): arm checkbox value.

        Returns:
            dict: JSON-safe action record, a blocked/cancelled dict, or {"error": str[, "traceback": str]}.
        """
        axis = str(axis).lower()
        if axis not in ("x", "y"):
            return {"error": "Offset axis must be `x` or `y`."}
        label = "Offset{}".format(axis.upper())
        blocked = self.require_control_level(1, "set {}".format(label))
        if blocked:
            return blocked
        cancelled = self.require_arm(arm, "set {}".format(label))
        if cancelled:
            return cancelled
        try:
            offset = float(offset_A)
            rec = self.runner.set_parameter(label, offset)
            return self.jsonable(rec.__dict__)
        except Exception as exc:
            return {"error": str(exc), "traceback": traceback.format_exc()}

    def set_offset_xy(self, offset_x_A, offset_y_A, arm):
        """Set OffsetX and OffsetY (Level 1 + arm).

        Args:
            offset_x_A (float): OffsetX in A.
            offset_y_A (float): OffsetY in A.
            arm (bool): arm checkbox value.

        Returns:
            dict: {"OffsetX": dict, "OffsetY": dict} JSON-safe action records, a blocked/cancelled dict, or
            {"error", "traceback"}.
        """
        blocked = self.require_control_level(1, "set OffsetX/Y")
        if blocked:
            return blocked
        cancelled = self.require_arm(arm, "set OffsetX/Y")
        if cancelled:
            return cancelled
        try:
            x_rec = self.runner.set_parameter("OffsetX", float(offset_x_A))
            y_rec = self.runner.set_parameter("OffsetY", float(offset_y_A))
            return {
                "OffsetX": self.jsonable(x_rec.__dict__),
                "OffsetY": self.jsonable(y_rec.__dict__),
            }
        except Exception as exc:
            return {"error": str(exc), "traceback": traceback.format_exc()}

    def set_scan_geometry_and_rotation(self, range_A, points, rotation_deg, arm):
        """Set scan range/points and then rotation (Level 1 + arm); rotation is skipped if geometry fails.

        Args:
            range_A (float): scan range in A.
            points (int | float): points per line.
            rotation_deg (float): rotation in deg.
            arm (bool): arm checkbox value.

        Returns:
            dict: {"geometry": dict, "rotation": dict | None}, or a blocked/cancelled dict.
        """
        blocked = self.require_control_level(1, "set scan geometry and rotation")
        if blocked:
            return blocked
        cancelled = self.require_arm(arm, "set scan geometry and rotation")
        if cancelled:
            return cancelled
        geometry = self.set_scan_geometry(range_A, points, arm=True)
        if isinstance(geometry, dict) and (geometry.get("error") or geometry.get("blocked") or geometry.get("cancelled")):
            return {"geometry": geometry, "rotation": None}
        rotation = self.set_rotation(rotation_deg, arm=True)
        return {"geometry": geometry, "rotation": rotation}

    def set_scan_slope(self, slope_x=None, slope_y=None, arm=False):
        """Set the scan slope (plane leveling) compensation (Level 1 + arm, |slope| <= level1_max_abs_scan_slope).

        Args:
            slope_x (float | None, optional): X slope in A/A; None leaves it unchanged. Defaults to None.
            slope_y (float | None, optional): Y slope in A/A; None leaves it unchanged. Defaults to None.
            arm (bool, optional): arm checkbox value. Defaults to False.

        Returns:
            dict: JSON-safe action record, a blocked/cancelled dict, or {"error", "traceback"}.
        """
        blocked = self.require_control_level(1, "set scan slope")
        if blocked:
            return blocked
        cancelled = self.require_arm(arm, "set scan slope")
        if cancelled:
            return cancelled
        try:
            rec = self.runner.set_scan_slope_leveling(
                slope_x=slope_x,
                slope_y=slope_y,
                max_abs_slope=self.safety_limits()["level1_max_abs_scan_slope"],
            )
            return self.jsonable(rec.__dict__)
        except Exception as exc:
            return {"error": str(exc), "traceback": traceback.format_exc()}

    # ---------- Scan Leveling tab: robust level check (same code as the agent's level-check step) ----------
    def level_figure(self, report=None):
        """recent-line mean profile with the robust slope and the plain line fit, plus the slope histogram

        Uses ``self._ag_level_last`` (set by _ag_robust_fast_x_slope: "xa" (np.ndarray, shape (nx,), A), "prof"
        (np.ndarray, shape (nx,), height in A), "slope"/"fit" (float, A/A), "flat" (float, 0..1), "y0"/"yn" (int,
        line range), "d" (np.ndarray, slopes over the ~30 A baseline in A/A), "lag_px" (int), "baseline_A" (float), "keep_lo"/"keep_hi" (float, A/A)). Without a
        measurement the report is printed as text instead.

        Args:
            report (dict | None, optional): report shown as text when there is no measurement. Defaults to None.

        Returns:
            matplotlib.figure.Figure: two-panel figure (profile, slope histogram).
        """
        import numpy as np
        L = getattr(self, "_ag_level_last", None)
        fig, (a1, a2) = plt.subplots(1, 2, figsize=(10, 3.8), constrained_layout=True,
                                     gridspec_kw={"width_ratios": [2, 1]})
        if not L:
            msg = json.dumps(self.jsonable(report), indent=1)[:600] if report else "no measurement yet"
            a1.text(0.02, 0.98, msg, va="top", ha="left", family="monospace", fontsize=8)
            a1.set_axis_off()
            a2.set_axis_off()
            return fig
        xa, prof = L["xa"], L["prof"]
        ok = np.isfinite(prof)
        c = float(np.nanmean(prof))
        a1.plot(xa[ok], prof[ok] - c, lw=1.0, color="0.25", label=f"mean of lines {L['y0']}..{L['y0'] + L['yn'] - 1}")
        xm = float(np.mean(xa))
        pt = L.get("prof_terrace")
        off = 0.0
        if pt is not None and np.isfinite(pt).any():
            okt = np.isfinite(pt)
            off = float(np.nanmin(prof[ok] - c)) - 0.3          # terrace points + fit drawn below the mean profile
            pt_ = pt[okt] - L["slope"] * xm
            a1.plot(xa[okt], off + pt_ - float(np.mean(pt_ - L["slope"] * (xa[okt] - xm))), ".", ms=2,
                    color="#1f5fa8", alpha=0.5, label=f"terrace points, per-line level removed ({L.get('terrace_frac', 0):.0%})")
        a1.plot(xa, off + L["slope"] * (xa - xm), lw=1.6, color="#1f5fa8",
                label=f"{L.get('method', 'robust')} {L['slope']:+.5f} A/A")
        if L.get("fit") is not None:
            a1.plot(xa, L["fit"] * (xa - xm), lw=1.0, ls="--", color="#b5461f",
                    label=f"plain line fit {L['fit']:+.5f} A/A")
        a1.set_xlabel("fast axis X (A)")
        a1.set_ylabel("height (A, mean removed)")
        a1.set_title(f"flat terrace fraction {L['flat']:.0%}", fontsize=10)
        a1.legend(fontsize=8)
        a1.grid(alpha=0.25)
        d = L["d"]
        lo, hi = L["keep_lo"], L["keep_hi"]
        w = max(hi - lo, 1e-6)
        dd = d[(d > lo - 2 * w) & (d < hi + 2 * w)]
        a2.hist(dd, bins=80, color="0.6")
        a2.axvspan(lo, hi, color="#1f5fa8", alpha=0.12, label="used (steps / molecule edges excluded)")
        a2.axvline(L["slope"], color="#1f5fa8", lw=1.4, label="terrace fit")
        if L.get("slope_diff") is not None:
            a2.axvline(L["slope_diff"], color="0.3", lw=1.0, ls=":", label=f"median {L['slope_diff']:+.5f}")
        a2.set_xlabel(f"slope dZ/dX over {L.get('baseline_A', '?')} A baseline (A/A)")
        a2.legend(fontsize=7)
        return fig

    def level_robust_measure(self, line_count):
        """read only: robust fast-axis slope of the recent lines of the running scan (CH0 topography)

        Args:
            line_count (int | float): number of recent scan lines to use.

        Returns:
            tuple: (matplotlib.figure.Figure: level_figure, dict: report with "slope_A_per_A" (float, A/A),
            "plain_fit_slope_A_per_A" (float | None), "flat_fraction" (float 0..1), "mostly_flat" (bool), "level_ok"
            (bool), "limit_A_per_A" (float), "rotation_deg" (float), "corrects" (str, slope key corrected),
            "current_slope_x"/"current_slope_y"; or {"dry_run": True} / {"error", "traceback"}).
        """
        if self.runner.dry_run:
            return self.level_figure({"dry_run": True}), {"dry_run": True}
        try:
            sl, flat, fit, rot, S = self._ag_robust_fast_x_slope(int(line_count))
            k_, f_ = self._ag_level_axis(rot)
            ln = self._lev_signs().get(f"{k_}@{int(round(rot)) % 360}") if k_ else None
            axis = (f"{k_} (learned sign {ln['sign']:+.0f}, {ln.get('n', 0)} confirmations)" if ln else
                    f"{k_} (sign not learned yet: the first correction probes it)") if k_ else \
                "none: rotate to 0, 90, 180 or 270 deg"
            LL = getattr(self, "_ag_level_last", None) or {}
            rep = {"slope_A_per_A": round(sl, 6), "method": LL.get("method"), "lines_used": LL.get("yn"),
                   "slope_diff_A_per_A": None if LL.get("slope_diff") is None else round(LL["slope_diff"], 6),
                   "plain_fit_slope_A_per_A": None if fit is None else round(fit, 6),
                   "flat_fraction": round(flat, 2), "mostly_flat": flat >= self.LEVEL_MIN_FLAT_FRAC,
                   "level_ok": abs(sl) <= self.LEVEL_MAX_SLOPE, "limit_A_per_A": self.LEVEL_MAX_SLOPE,
                   "rotation_deg": rot, "corrects": axis,
                   "current_slope_x": S.get("dsp-adv-scan-slope-x"), "current_slope_y": S.get("dsp-adv-scan-slope-y")}
            return self.level_figure(rep), rep
        except Exception as exc:
            rep = {"error": str(exc), "traceback": traceback.format_exc()}
            self._ag_level_last = None
            return self.level_figure(rep), rep

    def level_robust_correct(self, line_count, max_abs_delta, verify_delay_s, verify_lines, max_slope, arm):
        """level check + correction (agent's level-check step): only on a mostly flat surface, |delta| limited,
        verified after the delay; if worse the previous value is restored

        Level 1 + arm required; runs under the (non-blocking) operation gate.

        Args:
            line_count (int | float): recent scan lines to evaluate (waits up to 15 s for them).
            max_abs_delta (float): maximum |slope change| per correction in A/A.
            verify_delay_s (float): wait before verification in s.
            verify_lines (int | float): scan lines used for verification.
            max_slope (float): |slope| in A/A considered level.
            arm (bool): arm checkbox value.

        Returns:
            tuple: (matplotlib.figure.Figure: level_figure, dict: JSON-safe level-check result, or a
            blocked/cancelled/busy dict or {"error", "traceback"}).
        """
        blocked = self.require_control_level(1, "scan leveling correction") or self.require_arm(arm, "apply the leveling correction")
        if blocked:
            return self.level_figure(blocked), blocked
        operation_blocked = self.acquire_microscope_operation("scan leveling correction", blocking=False)
        if operation_blocked:
            return self.level_figure(operation_blocked), self.jsonable(operation_blocked)
        try:
            out = self._ag_step_level_check(goal=None, wait_lines=int(line_count), max_wait_s=15,
                                            dmax=float(max_abs_delta),
                                            verify_delay_s=float(verify_delay_s), verify_lines=int(verify_lines),
                                            max_slope=float(max_slope))
            return self.level_figure(out), self.jsonable(out)
        except Exception as exc:
            rep = {"error": str(exc), "traceback": traceback.format_exc()}
            return self.level_figure(rep), rep
        finally:
            self.release_microscope_operation()

    def level_other_axis(self, arm):
        """Level the other axis on the fly (Scan Leveling tab): rotation -90 deg while scanning, 32 lines, level that
        fast axis with its learned sign, rotation back (copilot_agent.skills.scan._ag_step_level_rotated).

        Level 1 + arm required; runs under the (non-blocking) operation gate.

        Args:
            arm (bool): arm checkbox value.

        Returns:
            tuple: (matplotlib.figure.Figure: level_figure, dict: JSON-safe result incl. "rotated" {"from", "to",
            "restored"}, or a blocked/cancelled/busy dict or {"error", "traceback"}).
        """
        blocked = self.require_control_level(1, "level the other axis") or self.require_arm(arm, "level the other axis")
        if blocked:
            return self.level_figure(blocked), blocked
        operation_blocked = self.acquire_microscope_operation("scan leveling other axis", blocking=False)
        if operation_blocked:
            return self.level_figure(operation_blocked), self.jsonable(operation_blocked)
        try:
            out = self._ag_step_level_rotated(goal=None, rotation=None)
            return self.level_figure(out), self.jsonable(out)
        except Exception as exc:
            rep = {"error": str(exc), "traceback": traceback.format_exc()}
            return self.level_figure(rep), rep
        finally:
            self.release_microscope_operation()


def build_ui(backend):
    """Build the Gradio Blocks UI and wire all tabs to the backend handlers.

    Tabs: Control Level, Chat, Live Microscope State Monitor, Scan Image, Tip / Landscape Analysis, Tip Tune
    Planner, Scan Leveling, GVP, Level 3 Protected, Armed Actions, plus the approach/agent tabs and lifecycle
    controls from the mixin modules.

    Args:
        backend (MicroscopeGradioBackend): backend providing all event handlers and config defaults.

    Returns:
        gradio.Blocks: the UI (not launched).

    Raises:
        SystemExit: if gradio is not installed.
    """
    try:
        import gradio as gr
    except ModuleNotFoundError as exc:
        raise SystemExit(
            "Gradio is not installed. Install it from this folder with:\n"
            "  python3 -m pip install -r requirements-gui.txt\n"
            "Then run:\n"
            "  ./microscope_gradio_gui.py --host 127.0.0.1 --port 7860\n"
        ) from exc

    gd = backend.gui_default

    with gr.Blocks(title="GXSM4 Local Microscope Copilot") as demo:
        gr.Markdown("# GXSM4 Local Microscope Copilot")
        status = gr.Textbox(value=backend.status_text(), label="Status", interactive=False)

        with gr.Tab("Control Level"):
            gr.Markdown(
                "Select the operator permission level for live-changing GUI actions."
            )
            control_level = gr.Dropdown(
                choices=[CONTROL_LEVELS[i] for i in sorted(CONTROL_LEVELS)],
                value=CONTROL_LEVELS[0],
                label="Control Level",
            )
            dconf_btn = gr.Button("Read GXSM dconf Settings / Limits")
            with gr.Row():
                op_status_btn = gr.Button("Show GUI Busy Flag")
                op_clear_btn = gr.Button("Clear GUI Busy Flag")
            level_report = gr.JSON(
                value={
                    "control_level": 0,
                    "description": CONTROL_LEVELS[0],
                    "help": CONTROL_LEVEL_HELP.strip(),
                    "safety_limits": backend.safety_limits(),
                },
                label="Control-level policy",
            )
            operation_report = gr.JSON(label="GUI busy-flag status")
            dconf_report = gr.JSON(label="Read-only GXSM dconf report")
            build_lifecycle_controls(gr, backend)
        control_level.change(backend.set_control_level, control_level, [status, level_report])
        op_status_btn.click(backend.microscope_operation_status, outputs=operation_report)
        op_clear_btn.click(backend.clear_microscope_operation_gate, outputs=operation_report)
        dconf_btn.click(backend.read_gxsm_dconf_settings, outputs=dconf_report)

        with gr.Tab("Chat"):
            gr.Markdown(
                "Ollama replies are advisory. Clear Level 1 chat commands "
                "(including start/stop scan and bounded parameter changes) can "
                "execute only when Control Level is 1+ and chat action arm is checked. "
                "LLM Intent Mode, when enabled, asks the model only for a strict "
                "JSON intent and then reparses it through the deterministic safety gates."
            )
            chat = gr.Chatbot(label="Ollama chat", height=420)
            with gr.Row():
                chat_arm = gr.Checkbox(
                    value=gd("chat.arm_level1_actions", False),
                    label="Arm Level 1 chat actions",
                )
                llm_intent_mode = gr.Checkbox(
                    value=gd("chat.llm_intent_mode", True),
                    label="LLM Intent Mode",
                )
            prompt = gr.Textbox(label="Prompt", placeholder="Ask for interpretation or a proposed next step")
            prompt.submit(
                backend.chat,
                [prompt, chat, chat_arm, llm_intent_mode],
                [prompt, chat],
            )

        build_agent_tab(gr, backend)
        build_approach_tab(gr, backend)

        with gr.Tab("Live Microscope State Monitor"):
            gr.Markdown(
                "Auto-updating fast live-state monitor from "
                "`gxsm4process.rt_query_xyz()` fast SHM mapped controller Volts. "
                "Visible X/Y/Z values are converted to Angstroms with "
                "cached/default `gxsm.get_instrument_gains()` values. "
                "The X/Y/Z gain fields are external amplifier factors used to "
                "compute effective piezo voltage from controller output voltage. "
                "The timer reads only the fast SHM monitors. Use the manual "
                "full refresh button to update instrument gains/GVP monitor "
                "details via PySHM."
            )
            with gr.Row():
                gain_choices = gd("live_readouts.xyz_gain_choices", ["1", "3", "6", "12", "24"])
                xyz_gain_x = gr.Dropdown(
                    choices=gain_choices,
                    value=gd("live_readouts.xyz_gain_x", "12"),
                    label="X external amplifier gain",
                )
                xyz_gain_y = gr.Dropdown(
                    choices=gain_choices,
                    value=gd("live_readouts.xyz_gain_y", "12"),
                    label="Y external amplifier gain",
                )
                xyz_gain_z = gr.Dropdown(
                    choices=gain_choices,
                    value=gd("live_readouts.xyz_gain_z", "24"),
                    label="Z external amplifier gain",
                )
                live_refresh_btn = gr.Button("Full Refresh / Update Gains")
            live_gauges = gr.HTML(label="Fast monitor gauges")
            xyz_report = gr.JSON(label="Fast XYZ monitor report")
            xyz_timer = gr.Timer(value=gd("live_readouts.fast_shm_timer_s", 0.2), active=True)
            xyz_timer.tick(
                backend.read_fast_live_dashboard_fast_shm_html,
                inputs=[xyz_gain_x, xyz_gain_y, xyz_gain_z],
                outputs=live_gauges,
                queue=False,
                show_progress="hidden",
                trigger_mode="always_last",
            )
            live_refresh_btn.click(
                backend.read_fast_live_dashboard,
                inputs=[xyz_gain_x, xyz_gain_y, xyz_gain_z],
                outputs=[live_gauges, xyz_report],
            )

        with gr.Tab("Scan Image"):
            with gr.Row():
                scan_channel = gr.Number(value=gd("scan_image.channel", 0), label="Channel", precision=0)
                scan_lines = gr.Number(
                    value=gd("scan_image.lines", 120),
                    label="Max get_slice chunk lines",
                    precision=0,
                )
                scan_auto = gr.Checkbox(
                    value=gd("scan_image.auto_refresh", False),
                    label="Auto refresh",
                )
                fetch_btn = gr.Button("Fetch And Plot")
            gr.Markdown(
                "Auto refresh keeps the last image visible. If another image "
                "or planner data fetch is active, only the status indicator "
                "changes and the current plot is retained."
            )
            scan_auto_status = gr.HTML(
                value=backend.scan_auto_refresh_status_html(
                    "idle",
                    "Auto refresh is off.",
                )
            )
            scan_plot = gr.Plot(label="Scan image")
            scan_profile = gr.Plot(label="Last scan-line profile")
            scan_meta = gr.JSON(label="Scan metadata")
            scan_refresh_timer = gr.Timer(value=gd("scan_image.refresh_interval_s", 1.0), active=True)
            fetch_btn.click(
                backend.fetch_scan_plot_with_profile,
                [scan_channel, scan_lines],
                [scan_plot, scan_profile, scan_meta],
            )
            scan_refresh_timer.tick(
                backend.auto_refresh_scan_plot,
                [scan_auto, scan_channel, scan_lines],
                [scan_plot, scan_profile, scan_meta, scan_auto_status],
            )

        with gr.Tab("Tip / Landscape Analysis"):
            with gr.Row():
                ana_channel = gr.Number(value=gd("analysis.channel", 0), label="Channel", precision=0)
                ana_lines = gr.Number(value=gd("analysis.lines", 160), label="Max get_slice chunk lines", precision=0)
                ana_prefix = gr.Textbox(value=gd("analysis.output_prefix", "gui_scan_analysis"), label="Output prefix")
                ana_btn = gr.Button("Analyze Current Scan")
            with gr.Row():
                ana_candidate_index = gr.Number(
                    value=gd("analysis.candidate_index", 1),
                    label="Candidate #",
                    precision=0,
                )
                ana_arm = gr.Checkbox(value=gd("analysis.arm_tip_move", False), label="Arm tip move")
                ana_read_tip_btn = gr.Button("Read / Mark Current Tip")
                ana_move_btn = gr.Button("Move Tip To Selected Candidate")
            gr.Markdown(
                "Click the analyzed image to select the nearest flat candidate. "
                "The move writes local ScanX/ScanY only, and is refused unless "
                "the scan/GVP state is ready. Current-tip markers are updated "
                "only by explicit button click."
            )
            ana_plot = gr.Plot(label="Analyzed image")
            ana_path = gr.Textbox(label="Saved report path", interactive=False)
            ana_report = gr.JSON(label="Analysis report")
            ana_btn.click(
                backend.analyze_current_scan,
                [ana_channel, ana_lines, ana_prefix],
                [ana_plot, ana_report, ana_path],
            )
            ana_read_tip_btn.click(
                backend.tip_planner_read_tip_position,
                outputs=[ana_plot, ana_report],
            )
            ana_move_btn.click(
                backend.tip_planner_move_to_candidate_update_plot,
                [ana_candidate_index, ana_arm],
                [ana_plot, ana_report],
            )
            if hasattr(ana_plot, "select"):
                def _analysis_plot_select(evt):
                    """Analysis plot click handler: select the nearest flat candidate.

                    Args:
                        evt (gradio.SelectData): plot select event.

                    Returns:
                        tuple: (int: candidate index, matplotlib Figure: re-plotted analysis, dict: selection report).
                    """
                    return backend.tip_planner_select_candidate_from_plot(evt)

                ana_plot.select(
                    _analysis_plot_select,
                    outputs=[ana_candidate_index, ana_plot, ana_report],
                )

        with gr.Tab("Tip Tune Planner"):
            gr.Markdown(
                "Planner workflow: analyze the current scan, mark flat work-site "
                "candidates and blobs, optionally move the stopped tip to a "
                "candidate, then run bounded scan/action/reassess cycles. "
                "ScanX/Y moves are refused while scanning."
            )
            planner_arm = gr.Checkbox(value=gd("tip_planner.arm_action", False), label="Arm one planner live action")
            planner_plot = gr.Plot(label="Planner annotated image")
            planner_progress = gr.Plot(label="Planner progress")
            with gr.Accordion("Analyze And Select Work Site", open=True):
                with gr.Row():
                    planner_channel = gr.Number(value=gd("tip_planner.channel", 0), label="Channel", precision=0)
                    planner_lines = gr.Number(value=gd("tip_planner.lines", 180), label="Max get_slice chunk lines", precision=0)
                    planner_patch = gr.Number(value=gd("tip_planner.patch_A", 80.0), label="Flat patch size (A)")
                    planner_candidates = gr.Number(value=gd("tip_planner.max_candidates", 12), label="Max candidates", precision=0)
                with gr.Row():
                    planner_max_blobs = gr.Number(value=gd("tip_planner.max_large_hazards", 8), label="Stop/search if large hazards >=", precision=0)
                    planner_prefix = gr.Textbox(value=gd("tip_planner.output_prefix", "gui_tip_planner"), label="Output prefix")
                    planner_analyze_btn = gr.Button("Analyze Tip And Flat Candidates")
                with gr.Row():
                    planner_candidate_index = gr.Number(value=gd("tip_planner.candidate_index", 1), label="Candidate #", precision=0)
                    planner_read_tip_btn = gr.Button("Read / Mark Current Tip")
                    planner_move_btn = gr.Button("Move Tip To Selected Candidate")
                planner_hazard_shift_btn = gr.Button(
                    "Compute And Set Blob-Avoiding Scan Offset",
                )
                gr.Markdown(
                    "Click the annotated image to select the nearest numbered "
                    "flat candidate. Movement still requires Control Level 1, "
                    "the planner arm checkbox, and a stopped scan/GVP state. "
                    "Current-tip markers are updated only by explicit button click."
                )

            with gr.Accordion("Offset Search For Cleaner Area", open=False):
                gr.Markdown(
                    "Plan or apply a partially overlapping OffsetX/Y shift if the "
                    "current frame contains too many large blobs. Offset moves "
                    "use non-rotated world coordinates and stop the scan first."
                )
                with gr.Row():
                    shift_direction = gr.Dropdown(
                        choices=[
                            "image_left",
                            "image_right",
                            "image_up",
                            "image_down",
                            "image_left_below",
                            "image_right_below",
                            "image_left_above",
                            "image_right_above",
                        ],
                        value=gd("tip_planner.shift_direction", "image_left_below"),
                        label="Search direction",
                    )
                    shift_range = gr.Number(value=gd("tip_planner.shift_range_A", 800.0), label="New scan range (A)")
                    shift_overlap = gr.Number(value=gd("tip_planner.shift_overlap_A", 250.0), label="Overlap (A)")
                    shift_points = gr.Number(value=gd("tip_planner.shift_points", 400), label="Points", precision=0)
                with gr.Row():
                    plan_shift_btn = gr.Button("Plan Offset Shift")
                    start_after_shift = gr.Checkbox(value=gd("tip_planner.start_after_shift", True), label="Start scan after shift")
                    apply_shift_btn = gr.Button("Apply Offset Shift")

            with gr.Accordion("Automated Tip-Improvement Loop", open=False):
                gr.Markdown(
                    "Runs or joins a scan, waits for enough lines, assesses tip and dFreq, "
                    "moves to a clean candidate after stopping the scan, executes "
                    "a gentle pulse/tune action, and repeats. Stops when quality "
                    "and dFreq are satisfactory, when blob count is too high, or "
                    "when max cycles is reached. The first cycle can also use the "
                    "already analyzed planner image. Requires exact confirmation."
                )
                with gr.Row():
                    loop_cycles = gr.Number(value=gd("tip_planner.loop_max_cycles", 2), label="Max cycles", precision=0)
                    loop_min_lines = gr.Number(value=gd("tip_planner.loop_min_lines", 140), label="Minimum evidence lines", precision=0)
                    loop_range = gr.Number(value=gd("tip_planner.loop_range_A", 700.0), label="Diagnostic range (A)")
                    loop_points = gr.Number(value=gd("tip_planner.loop_points", 400), label="Points", precision=0)
                with gr.Row():
                    loop_evidence_source = gr.Dropdown(
                        choices=[
                            "start_new_scan",
                            "take_over_running_scan",
                            "existing_image",
                        ],
                        value=gd("tip_planner.loop_evidence_source", "start_new_scan"),
                        label="First-cycle evidence source",
                    )
                    loop_max_blobs = gr.Number(value=gd("tip_planner.loop_max_large_hazards", 8), label="Stop/search if large hazards >=", precision=0)
                    loop_df_ok = gr.Number(value=gd("tip_planner.loop_max_abs_dfreq_Hz", 4.0), label="Max |dFreq| OK (Hz)")
                    loop_auto_shift = gr.Checkbox(value=gd("tip_planner.loop_auto_shift_on_blobs", False), label="Auto shift on too many blobs")
                loop_confirm = gr.Textbox(
                    label="Loop confirmation",
                    placeholder="Type EXECUTE TIP LOOP",
                )
                loop_btn = gr.Button("Run Tip Tune Planner Loop")
            planner_report = gr.JSON(label="Planner report")
            with gr.Row():
                planner_stop_btn = gr.Button(
                    "Stop Tip Tune Planner Loop",
                    variant="stop",
                )
                planner_clear_reason = gr.Textbox(
                    value=gd("tip_planner.clear_history_reason", "operator hyper jump / new world"),
                    label="Clear history reason",
                )
                planner_clear_btn = gr.Button("Clear Planner / Landscape History")
            planner_activity = gr.HTML(value=backend.tip_planner_activity_html())
            planner_activity_timer = gr.Timer(
                value=gd("tip_planner.activity_refresh_s", 1.0),
                active=True,
            )
            planner_activity_timer.tick(
                backend.tip_planner_activity_html,
                outputs=planner_activity,
            )
            planner_stop_btn.click(
                backend.request_stop_tip_planner_loop,
                outputs=[planner_report, planner_activity],
            )
            planner_clear_btn.click(
                backend.clear_tip_planner_history,
                inputs=planner_clear_reason,
                outputs=[planner_report, planner_activity],
            )
            planner_analyze_btn.click(
                backend.tip_planner_analyze_current_scan,
                [
                    planner_channel,
                    planner_lines,
                    planner_patch,
                    planner_candidates,
                    planner_max_blobs,
                    planner_prefix,
                ],
                [planner_plot, planner_progress, planner_report],
            )
            planner_move_btn.click(
                backend.tip_planner_move_to_candidate_update_plot,
                [planner_candidate_index, planner_arm],
                [planner_plot, planner_report],
            )
            planner_hazard_shift_btn.click(
                backend.tip_planner_compute_apply_hazard_avoiding_offset,
                [
                    shift_range,
                    shift_overlap,
                    shift_points,
                    start_after_shift,
                    planner_arm,
                ],
                [planner_plot, planner_progress, planner_report],
            )
            planner_read_tip_btn.click(
                backend.tip_planner_read_tip_position,
                outputs=[planner_plot, planner_report],
            )
            if hasattr(planner_plot, "select"):
                def _planner_plot_select(evt):
                    """Planner plot click handler: select the nearest flat candidate.

                    Args:
                        evt (gradio.SelectData): plot select event.

                    Returns:
                        tuple: (int: candidate index, matplotlib Figure: re-plotted analysis, dict: selection report).
                    """
                    return backend.tip_planner_select_candidate_from_plot(evt)

                planner_plot.select(
                    _planner_plot_select,
                    outputs=[planner_candidate_index, planner_plot, planner_report],
                )
            plan_shift_btn.click(
                backend.tip_planner_plan_offset_shift,
                [shift_direction, shift_range, shift_overlap],
                planner_report,
            )
            apply_shift_btn.click(
                backend.tip_planner_apply_offset_shift,
                [
                    shift_direction,
                    shift_range,
                    shift_overlap,
                    shift_points,
                    start_after_shift,
                    planner_arm,
                ],
                planner_report,
            )
            loop_btn.click(
                backend.run_tip_planner_loop,
                [
                    loop_cycles,
                    planner_channel,
                    loop_min_lines,
                    loop_range,
                    loop_points,
                    loop_max_blobs,
                    loop_df_ok,
                    loop_auto_shift,
                    shift_direction,
                    loop_evidence_source,
                    loop_confirm,
                    planner_arm,
                ],
                [planner_plot, planner_progress, planner_report],
            )

        with gr.Tab("Scan Leveling"):
            gr.Markdown(
                "Robust level check of the running scan (CH0 topography, the same code as the agent's level-check step): "
                "fast-axis slope from a line fit to the dominant terrace of each recent line -- molecules, islands and "
                "other terraces are excluded; the plain line fit is shown for comparison. Correct only on a mostly "
                "flat surface (>= 60 % flat terrace) and at Rotation 0 (corrects slope-x) or 90 (slope-y)."
            )
            with gr.Row():
                level_lines = gr.Number(value=gd("scan_leveling.recent_line_count", 64), label="Recent line count", precision=0)
                measure_level_btn = gr.Button("Measure (read only)")
            level_plot = gr.Plot(label="Recent-line mean profile, robust slope vs plain fit; slope histogram")
            gr.Markdown(
                "Correction is Level 1 and arm-gated. The correction sign is learned per axis and rotation (a small "
                "probe change the first time; a wrong-way step is undone, noted and the sign flipped -- "
                "logs/leveling_sign.json). Each step is verified on lines scanned after the change."
            )
            with gr.Row():
                level_arm = gr.Checkbox(value=False, label="Arm leveling correction")
                apply_level_btn = gr.Button("Level check + correct", variant="primary")
                other_level_btn = gr.Button("Level other axis (rotate -90 deg on the fly, then back)")
            with gr.Accordion("Advanced", open=False):
                with gr.Row():
                    max_abs_delta = gr.Number(value=gd("scan_leveling.max_abs_delta", 0.005), label="Max abs delta")
                    level_max = gr.Number(value=backend.LEVEL_MAX_SLOPE, label="Level OK below (A/A)")
                    verify_delay = gr.Number(value=gd("scan_leveling.verify_delay_s", 20.0), label="Verify delay (s)")
                    verify_lines = gr.Number(value=gd("scan_leveling.verify_line_count", 16), label="Verify line count",
                                             precision=0)
            level_report = gr.JSON(label="Leveling report")
            measure_level_btn.click(backend.level_robust_measure, [level_lines], [level_plot, level_report])
            other_level_btn.click(backend.level_other_axis, [level_arm], [level_plot, level_report])
            apply_level_btn.click(
                backend.level_robust_correct,
                [level_lines, max_abs_delta, verify_delay, verify_lines, level_max, level_arm],
                [level_plot, level_report],
            )

        with gr.Tab("GVP"):
            gr.Markdown(
                "GVP load actions are Level 1 and arm-gated. Execution additionally "
                "requires typing `EXECUTE GVP`. Tip-tune Z-dip uses the captured "
                "`gvp_tip_tune_template_current_latest.json` template and rewrites "
                "all vector values/FB flags before loading."
            )
            gvp_arm = gr.Checkbox(value=gd("gvp.arm_action", False), label="Arm one GVP action")
            with gr.Accordion("Bias Pulse GVP", open=True):
                with gr.Row():
                    pulse_du = gr.Number(value=gd("gvp.bias_pulse_du_V", 2.0), label="Bias pulse du (V)")
                    load_pulse_btn = gr.Button("Load Bias Pulse GVP Only")
            with gr.Accordion("Tip Tune GVP: Z Dip", open=True):
                gr.Markdown(
                    "Gentle starting point: contact bias 0 V, dip depth 5 A. "
                    "Dip depth is entered as a positive magnitude; the GVP program "
                    "uses a negative Z step for indentation and a positive pull-out. "
                    "Ramp time sets vec 2 indentation and vec 4 pull-out timing "
                    "and is limited to 1..60 s. "
                    "Vec 1 removes the actual scan bias, vec 3 applies the contact "
                    "bias, vec 6 removes contact bias, and vec 7 restores scan bias."
                )
                with gr.Row():
                    tip_contact_bias = gr.Number(value=gd("gvp.tip_contact_bias_V", 0.0), label="Contact bias (V)")
                    tip_dip_depth = gr.Number(value=gd("gvp.tip_dip_depth_A", 5.0), label="Dip depth magnitude (A)")
                    tip_ramp_time = gr.Number(value=gd("gvp.tip_ramp_time_s", 30.0), label="Vec 2/4 ramp time (s)")
                    load_tip_tune_btn = gr.Button("Load Tip Tune Z-Dip GVP")
            with gr.Accordion("Execute Loaded GVP", open=True):
                gvp_confirm = gr.Textbox(
                    label="GVP execute confirmation",
                    placeholder="Type EXECUTE GVP to run loaded GVP",
                )
                execute_gvp_btn = gr.Button("Execute Loaded GVP And Plot")
                gvp_wait_s = gr.Number(value=gd("gvp.execute_wait_s", 300.0), label="Max wait for GVP completion (s)")
                gvp_stop_btn = gr.Button(
                    "GVP STOP: NULL VECTORS + EXECUTE",
                    variant="stop",
                    elem_id="gvp_emergency_stop",
                )
                gvp_plot = gr.Plot(label="GVP VP data: ZS, current, dFreq")
            gvp_report = gr.JSON(label="GVP result")
            load_pulse_btn.click(
                backend.load_bias_pulse,
                [pulse_du, gvp_arm],
                gvp_report,
            )
            load_tip_tune_btn.click(
                backend.load_tip_tune_gvp,
                [tip_contact_bias, tip_dip_depth, tip_ramp_time, gvp_arm],
                gvp_report,
            )
            execute_gvp_btn.click(
                backend.execute_loaded_gvp_with_plot,
                [gvp_confirm, gvp_wait_s, gvp_arm],
                [gvp_plot, gvp_report],
            )
            gvp_stop_btn.click(
                backend.emergency_stop_gvp,
                outputs=gvp_report,
            )

        with gr.Tab("Level 3 Protected"):
            gr.Markdown(
                "Extreme actions: coarse motion and auto approach. These require "
                "Control Level 3, the Level 3 arm checkbox, and exact typed "
                "confirmation. Keep `script-control` enabled only while actively "
                "supervising; set it to 0 to abort watchdog-style loops."
            )
            emergency_stop_btn = gr.Button(
                "EMERGENCY STOP COARSE MOTION",
                variant="stop",
                elem_id="level3_emergency_stop",
            )
            gr.Markdown(
                "**Emergency stop sends zero-step, zero-volt THV5 stop commands "
                "immediately. It does not require arming or confirmation.**"
            )
            with gr.Row():
                level3_arm = gr.Checkbox(value=gd("level3.arm_action", False), label="Arm Level 3 action")
                level3_confirm = gr.Textbox(
                    label="Level 3 confirmation",
                    placeholder="Type EXECUTE LEVEL 3",
                )
                level3_tel_btn = gr.Button("Read Level 3 Telemetry")
            with gr.Row():
                script_control = gr.Checkbox(value=gd("level3.script_control_enabled", True), label="script-control enabled")
                script_control_btn = gr.Button("Set script-control")
            gr.Markdown(
                "Coarse Z-down uses THV5 Z, direction -1, period 0.5 s, 30 V. "
                "Burstcount is capped at 5 in this GUI. Z direction -1 is "
                "DANGEROUS: fast tip-down coarse motion."
            )
            with gr.Row():
                coarse_burstcount = gr.Number(value=gd("level3.z_down_burstcount", 1), label="Z-down burstcount", precision=0)
                coarse_z_btn = gr.Button("Execute Coarse Z Down")
            gr.Markdown(
                "Generic THV coarse move. Direction signs are controller signs; "
                "use only with an explicit operator coordinate plan. Normal "
                "coarse moves are capped at burstcount 5 and 100 HV V."
            )
            with gr.Row():
                coarse_channel = gr.Dropdown(choices=["X", "Y", "Z"], value=gd("level3.coarse_channel", "Z"), label="Channel")
                coarse_direction = gr.Dropdown(
                    choices=["-1", "+1"],
                    value=gd("level3.coarse_direction", "-1"),
                    label="Direction",
                )
                coarse_generic_burst = gr.Number(value=gd("level3.coarse_burstcount", 1), label="Burstcount", precision=0)
            with gr.Row():
                coarse_period = gr.Number(value=gd("level3.coarse_period_s", 0.5), label="Period (s)")
                coarse_voltage = gr.Number(value=gd("level3.coarse_voltage_HV_V", 30.0), label="Voltage (HV V)")
                coarse_generic_btn = gr.Button("Execute Generic Coarse Move")
            gr.Markdown(
                "Extra-protected large/fast coarse motion. Period is fixed at "
                "0.5 s. Burstcount can be up to 5000 and voltage up to 100 HV V. "
                "This requires the separate phrase `EXECUTE LEVEL 3 LARGE MOTION`. "
                "Z direction -1 is DANGEROUS: fast tip-down coarse motion."
            )
            with gr.Row():
                large_confirm = gr.Textbox(
                    label="Large-motion confirmation",
                    placeholder="Type EXECUTE LEVEL 3 LARGE MOTION",
            )
            with gr.Row():
                large_channel = gr.Dropdown(choices=["X", "Y", "Z"], value=gd("level3.large_channel", "X"), label="Channel")
                large_direction = gr.Dropdown(
                    choices=["-1", "+1"],
                    value=gd("level3.large_direction", "+1"),
                    label="Direction",
                )
                large_burst = gr.Number(value=gd("level3.large_burstcount", 100), label="Burstcount", precision=0)
            with gr.Row():
                large_voltage = gr.Number(value=gd("level3.large_voltage_HV_V", 30.0), label="Voltage (HV V)")
                large_btn = gr.Button("Execute Large Coarse Move")
            gr.Markdown(
                "Protected auto approach follows the watchdog pattern: set current, "
                "check Z range, retract, apply one or more coarse Z-down bursts, "
                "abort on script-control=0, dFreq limit, or max steps."
            )
            with gr.Row():
                approach_current = gr.Number(value=gd("level3.approach_current_nA", 0.013), label="Approach current (nA)")
                approach_steps = gr.Number(value=gd("level3.approach_steps_per_cycle", 1), label="Coarse steps/cycle", precision=0)
                approach_max_steps = gr.Number(value=gd("level3.approach_max_total_steps", 3), label="Max total steps", precision=0)
            with gr.Row():
                approach_df_limit = gr.Number(value=gd("level3.approach_max_abs_dfreq_Hz", 5.0), label="Max abs dFreq (Hz)")
                approach_timeout = gr.Number(value=gd("level3.approach_check_timeout_s", 30.0), label="Check timeout (s)")
                approach_btn = gr.Button("Execute Protected Auto Approach")
            level3_report = gr.JSON(label="Level 3 result")
            emergency_stop_btn.click(
                backend.level3_emergency_stop_coarse_motion,
                outputs=level3_report,
            )
            level3_tel_btn.click(backend.level3_telemetry, outputs=level3_report)
            script_control_btn.click(
                backend.level3_set_script_control,
                [script_control, level3_confirm, level3_arm],
                level3_report,
            )
            coarse_z_btn.click(
                backend.level3_coarse_z_down,
                [coarse_burstcount, level3_confirm, level3_arm],
                level3_report,
            )
            coarse_generic_btn.click(
                backend.level3_coarse_move,
                [
                    coarse_channel,
                    coarse_direction,
                    coarse_generic_burst,
                    coarse_period,
                    coarse_voltage,
                    level3_confirm,
                    level3_arm,
                ],
                level3_report,
            )
            large_btn.click(
                backend.level3_large_coarse_move,
                [
                    large_channel,
                    large_direction,
                    large_burst,
                    large_voltage,
                    large_confirm,
                    level3_arm,
                ],
                level3_report,
            )
            approach_btn.click(
                backend.level3_auto_approach,
                [
                    approach_current,
                    approach_steps,
                    approach_max_steps,
                    approach_df_limit,
                    approach_timeout,
                    level3_confirm,
                    level3_arm,
                ],
                level3_report,
            )

        with gr.Tab("Armed Actions"):
            gr.Markdown(
                "Live-changing actions require the arm checkbox. In dry-run mode, "
                "actions are recorded but not sent to GXSM4. Start the GUI with "
                "`--live` to enable real microscope calls. Level 1 allows only "
                "bounded basic operations. Levels 2 and 3 are placeholders for "
                "future advanced/extreme workflows."
            )
            arm = gr.Checkbox(value=gd("armed_actions.arm_action", False), label="Arm one live action")
            with gr.Row():
                stop_btn = gr.Button("Stop Scan")
                start_btn = gr.Button("Start Scan")
            with gr.Row():
                bias_V = gr.Number(value=gd("armed_actions.bias_V", 0.1), label="Bias target (V)")
                set_bias_btn = gr.Button("Set Bias")
            with gr.Row():
                current_value = gr.Number(value=gd("armed_actions.current_value", 10.0), label="Current target")
                current_unit = gr.Dropdown(choices=["pA", "nA"], value=gd("armed_actions.current_unit", "pA"), label="Current unit")
                set_current_btn = gr.Button("Set Current Setpoint")
            with gr.Row():
                scan_speed = gr.Number(value=gd("armed_actions.scan_speed_A_s", 700.0), label="Scan speed (A/s)")
                scan_range = gr.Number(value=gd("armed_actions.scan_range_A", 700.0), label="Current scan range (A)")
                set_speed_btn = gr.Button("Set Scan Speed")
            with gr.Accordion("Scan Geometry", open=True):
                gr.Markdown(
                    "Sets square RangeX/RangeY and PointsX/PointsY. "
                    "StepsX/Y are informational only: Range/(Points-1). "
                    "Rotation is in degrees and may be changed live with caution."
                )
                with gr.Row():
                    geometry_range = gr.Number(value=gd("armed_actions.geometry_range_A", 700.0), label="Scan range X/Y (A)")
                    geometry_points = gr.Number(value=gd("armed_actions.geometry_points", 400), label="Scan points X/Y", precision=0)
                    geometry_rotation = gr.Number(value=gd("armed_actions.geometry_rotation_deg", 90.0), label="Rotation (deg)")
                with gr.Row():
                    set_geometry_btn = gr.Button("Set Range And Points")
                    set_rotation_btn = gr.Button("Set Rotation")
                    set_geometry_rotation_btn = gr.Button("Set Geometry And Rotation")
            with gr.Row():
                cp_dB = gr.Number(value=gd("armed_actions.feedback_cp_dB", -90.0), label="Feedback CP (dB)")
                ci_dB = gr.Number(value=gd("armed_actions.feedback_ci_dB", -90.0), label="Feedback CI (dB)")
                set_feedback_btn = gr.Button("Set Feedback CP/CI")
            action_report = gr.JSON(label="Action result")
            stop_btn.click(backend.stop_scan, arm, action_report)
            start_btn.click(backend.start_scan, arm, action_report)
            set_bias_btn.click(backend.set_bias, [bias_V, arm], action_report)
            set_current_btn.click(
                backend.set_current,
                [current_value, current_unit, arm],
                action_report,
            )
            set_speed_btn.click(
                backend.set_scan_speed,
                [scan_speed, scan_range, arm],
                action_report,
            )
            set_geometry_btn.click(
                backend.set_scan_geometry,
                [geometry_range, geometry_points, arm],
                action_report,
            )
            set_rotation_btn.click(
                backend.set_rotation,
                [geometry_rotation, arm],
                action_report,
            )
            set_geometry_rotation_btn.click(
                backend.set_scan_geometry_and_rotation,
                [geometry_range, geometry_points, geometry_rotation, arm],
                action_report,
            )
            set_feedback_btn.click(
                backend.set_feedback_cp_ci,
                [cp_dB, ci_dB, arm],
                action_report,
            )

    return demo


def _start_memory_log(period_s=600):
    """one line every period_s to stderr (logs/gradio.log): RSS, swap, threads, child processes, pyplot figures,
    gc objects -- the copilot was killed by systemd-oomd on 2026-12-13 after days of growth (cause unknown)

    Starts a daemon thread "mem-log".

    Args:
        period_s (float, optional): logging period in s. Defaults to 600.

    Returns:
        None.
    """
    import gc
    import threading

    def _go():
        """Thread loop: log one MEM line (VmRSS, VmSwap, Threads, children, pyplot figures, gc objects) to stderr
        every ``period_s`` seconds, forever.

        Returns:
            None. (Never returns.)
        """
        while True:
            try:
                kv = {}
                for line in open("/proc/self/status"):
                    k, _, v = line.partition(":")
                    if k in ("VmRSS", "VmSwap", "Threads"):
                        kv[k] = v.strip()
                kids = 0
                try:
                    kids = len(open(f"/proc/self/task/{os.getpid()}/children").read().split())
                except Exception:
                    pass
                figs = -1
                if "matplotlib.pyplot" in sys.modules:
                    figs = len(sys.modules["matplotlib.pyplot"].get_fignums())
                print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} MEM rss={kv.get('VmRSS')} swap={kv.get('VmSwap')} "
                      f"threads={kv.get('Threads')} children={kids} pyplot_figs={figs} gc_objs={len(gc.get_objects())}",
                      file=sys.stderr, flush=True)
            except Exception as e:
                print(f"MEM log failed: {e}", file=sys.stderr, flush=True)
            time.sleep(period_s)

    threading.Thread(target=_go, daemon=True, name="mem-log").start()


def main(argv=None):
    """Command-line entry point: parse arguments, load config, build the backend and UI, and launch Gradio.

    Options: --config, --controller-config, --gui-config, --model, --live, --host, --port, --share, --https,
    --ssl-certfile, --ssl-keyfile, --auth-user, --auth-password-env, --auth-password-file, --require-auth.
    Also starts the periodic memory log.

    Args:
        argv (list[str] | None, optional): argument list; None uses sys.argv. Defaults to None.

    Returns:
        None. (Blocks in demo.launch.)

    Raises:
        SystemExit: on incomplete/unreadable HTTPS cert/key files, missing gradio, or required auth missing.
    """
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--config",
        default=str(SCRIPT_DIR / "local_microscope_copilot_config.json"),
    )
    parser.add_argument(
        "--controller-config",
        default=str(DEFAULT_CONTROLLER_CONFIG),
        help="Controller safety limits, ranges, confirmations, and endpoint settings.",
    )
    parser.add_argument(
        "--gui-config",
        default=str(DEFAULT_GUI_CONFIG),
        help="GUI widget defaults and display/refresh settings.",
    )
    parser.add_argument("--model")
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--host", default="")
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--share", action="store_true")
    parser.add_argument(
        "--https",
        action="store_true",
        help="Enable HTTPS using the default local certificate/key paths.",
    )
    parser.add_argument("--ssl-certfile", default="")
    parser.add_argument("--ssl-keyfile", default="")
    parser.add_argument(
        "--auth-user",
        default=DEFAULT_AUTH_USER,
        help="Username for the optional microscope GUI login.",
    )
    parser.add_argument(
        "--auth-password-env",
        default=DEFAULT_AUTH_PASSWORD_ENV,
        help="Environment variable containing the GUI login password.",
    )
    parser.add_argument(
        "--auth-password-file",
        default=str(DEFAULT_AUTH_PASSWORD_FILE),
        help="Local file containing the GUI login password.",
    )
    parser.add_argument(
        "--require-auth",
        action="store_true",
        help="Fail startup unless a GUI login password is available.",
    )
    args = parser.parse_args(argv)

    os.chdir(SCRIPT_DIR)
    config = load_config(
        args.config,
        controller_config_path=args.controller_config,
        gui_config_path=args.gui_config,
    )
    if args.model:
        config["model"] = args.model
    backend = MicroscopeGradioBackend(config, live=args.live)
    demo = build_ui(backend)
    server_defaults = config.get("gui", {}).get("server", {})
    host = args.host or server_defaults.get("host", "127.0.0.1")
    port = int(args.port or server_defaults.get("port", 7860))
    launch_kwargs = {
        "server_name": host,
        "server_port": port,
        "share": args.share,
        "show_error": True,
        "css": EMERGENCY_STOP_CSS,
    }
    ssl_cert_default = server_defaults.get("ssl_certfile", DEFAULT_SSL_CERTFILE)
    ssl_key_default = server_defaults.get("ssl_keyfile", DEFAULT_SSL_KEYFILE)
    ssl_certfile = args.ssl_certfile or (ssl_cert_default if args.https else "")
    ssl_keyfile = args.ssl_keyfile or (ssl_key_default if args.https else "")
    if ssl_certfile or ssl_keyfile:
        if not (ssl_certfile and ssl_keyfile):
            raise SystemExit("HTTPS requires both --ssl-certfile and --ssl-keyfile.")
        if not os.access(ssl_certfile, os.R_OK):
            raise SystemExit("SSL certfile is not readable: {}".format(ssl_certfile))
        if not os.access(ssl_keyfile, os.R_OK):
            raise SystemExit("SSL keyfile is not readable: {}".format(ssl_keyfile))
        launch_kwargs["ssl_certfile"] = ssl_certfile
        launch_kwargs["ssl_keyfile"] = ssl_keyfile
        launch_kwargs["ssl_verify"] = False
    auth, auth_report = resolve_gradio_auth(
        username=args.auth_user,
        password_env=args.auth_password_env,
        password_file=args.auth_password_file,
        require_auth=args.require_auth,
    )
    if auth is not None:
        launch_kwargs["auth"] = auth
        print(
            "Microscope GUI login enabled for user '{}' from {}.".format(
                auth_report["username"],
                auth_report["password_source"],
            )
        )
    elif host not in ("127.0.0.1", "localhost"):
        print(
            "WARNING: Microscope GUI authentication is disabled while binding "
            "to {}. Set {} or create {} and use --require-auth for access "
            "control.".format(
                host,
                args.auth_password_env,
                args.auth_password_file,
            )
        )
    _start_memory_log()
    demo.launch(**launch_kwargs)


if __name__ == "__main__":
    main()
