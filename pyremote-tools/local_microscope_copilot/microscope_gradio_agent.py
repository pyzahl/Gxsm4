"""microscope_gradio_agent.py -- compatibility shim: the SPM agent now lives in the copilot_agent package.

Restructured 2026-12-21 (pure code move, see copilot_agent/__init__.py for the layout):
    copilot_agent/loop.py        agentic loop (perceive -> think -> decide -> act -> record)
    copilot_agent/tasks/         plan builders (one file per task family)
    copilot_agent/skills/        step implementations
    copilot_agent/live_view.py   live perception of the running scan
    copilot_agent/gui/           Gradio tabs and controls
    recognition/                 image / feature recognition, looked up by task name (recognition/tasks.json)
"""
from copilot_agent import (  # noqa: F401  (re-exported for microscope_gradio_gui.py and scripts)
    AgentExecutorMixin, AgentGuiMixin, AgentLiveMixin, GoalGuiMixin, GuiLifecycleMixin, build_agent_exec_controls,
    build_agent_tab, build_goal_controls, build_lifecycle_controls,
)
from copilot_agent.common import _goal_ok, agent_files, latest_session_folder, scenarios, vram_used_mb  # noqa: F401
from copilot_agent.constants import *  # noqa: F401,F403
