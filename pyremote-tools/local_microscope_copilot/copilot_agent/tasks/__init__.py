"""copilot_agent.tasks -- plan builders. A task turns a goal action into an executor plan: a list of step dicts
{"title": str, "level": 1|2, "auto": bool|"dip"|"xy", "fn": callable -> result dict, "own_lock": bool (optional)},
stored in self._agent_plan and run by the loop (copilot_agent/loop.py). One file per task family."""
from .afm_here import AfmHereTaskMixin
from .co_pick import CoPickTaskMixin
from .followup import FollowupTaskMixin
from .new_site import NewSiteTaskMixin
from .scan_frame import ScanFrameTaskMixin
from .tip import TipTaskMixin


class AgentTasksMixin(ScanFrameTaskMixin, TipTaskMixin, CoPickTaskMixin, NewSiteTaskMixin, AfmHereTaskMixin,
                      FollowupTaskMixin):
    """All task (plan builder) mixins of the agent."""
