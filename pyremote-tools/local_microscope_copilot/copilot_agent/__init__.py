"""copilot_agent -- the SPM agent of the copilot GUI, split by role (restructured 2026-12-21 from
microscope_gradio_agent.py, which remains as a compatibility shim).

Layout:
    loop.py         the agentic loop: perceive -> think -> decide -> act -> record (the only place that chains steps)
    handover.py     operator takeover, hand-back, position check before a dip, session end
    sequence.py     operator sequences ('stop; tune; hyperjump; continue') driven by the loop's tick
    job.py          jobs in plain words: card, supervisor with retry rules, watch-only job
    model_router.py local model -> external model -> coded rule
    tasks/          plan builders, one file per task family (scan frame, tip, CO pick, new site, AFM here, follow-up)
    skills/         step implementations (scan, tip, CO, AFM, AFM Z control, coarse moves, basic I/O)
    live_view.py    perception of the running scan (live picture, live analysis, AFM quality, coverage map)
    gui/            Gradio tabs/controls (advisor, executor controls, goals, lifecycle)
    constants.py    tuning constants; common.py shared helpers
Image/feature recognition is not here: it is looked up by task name through the recognition registry
(recognition/, tasks in recognition/tasks.json).

All classes are mixins of MicroscopeGradioBackend (microscope_gradio_gui.py) and share its state (self.runner,
self._agent_plan, ...)."""
from .gui.advisor_tab import AgentGuiMixin, build_agent_tab
from .gui.goals_tab import GoalGuiMixin, build_goal_controls
from .gui.lifecycle import GuiLifecycleMixin, build_lifecycle_controls
from .gui.exec_controls import build_agent_exec_controls
from .handover import HandoverMixin
from .job import JobMixin
from .live_view import AgentLiveViewMixin
from .loop import AgentLoopMixin
from .sequence import SequenceMixin
from .skills import AgentSkillsMixin
from .tasks import AgentTasksMixin


class AgentExecutorMixin(JobMixin, SequenceMixin, AgentLoopMixin, HandoverMixin, AgentTasksMixin, AgentSkillsMixin):
    """Loop + tasks + skills (the former AgentExecutorMixin and the loop parts of AgentLiveMixin/GoalGuiMixin)."""


class AgentLiveMixin(AgentLiveViewMixin):
    """Live perception (the former AgentLiveMixin minus the loop parts)."""


__all__ = ["AgentGuiMixin", "AgentExecutorMixin", "AgentLiveMixin", "GoalGuiMixin", "GuiLifecycleMixin",
           "build_agent_tab", "build_lifecycle_controls", "build_goal_controls", "build_agent_exec_controls"]
