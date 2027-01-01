"""copilot_agent.skills -- step implementations used by the tasks. A skill is a method that does one microscope
operation and returns a result dict; {"error": ...}, {"blocked": ...} or {"stop": ...} stops the plan. Skills run
inside the operation lock (unless the step says own_lock) and never decide the next step themselves."""
from .adaptive import AdaptiveSkillMixin
from .afm import AfmSkillMixin
from .afm_z import AfmZSkillMixin
from .co import CoSkillMixin
from .coarse import CoarseSkillMixin
from .io import IoSkillMixin
from .scan import ScanSkillMixin
from .tip import TipSkillMixin


class AgentSkillsMixin(IoSkillMixin, ScanSkillMixin, TipSkillMixin, CoSkillMixin, AfmSkillMixin, AfmZSkillMixin,
                       CoarseSkillMixin, AdaptiveSkillMixin):
    """All skill mixins of the agent."""
