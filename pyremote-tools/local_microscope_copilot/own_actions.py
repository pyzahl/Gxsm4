"""own_actions.py -- record of the copilot's own scan starts / stops and settings.

Used to tell the operator's actions in GXSM from the copilot's own ones (copilot_agent/handover.py). Kept outside the
copilot_agent package so that microscope_actions.py can import it without the agent."""
import collections
import time

# settings compared with the agent's own last value: remote id -> (label, absolute tolerance, relative tolerance)
WATCHED_SETTINGS = {
    "dsp-fbs-bias": ("bias (V)", 0.0005, 0.02),
    "dsp-fbs-mx0-current-set": ("current setpoint (nA)", 0.0005, 0.02),
    "OffsetX": ("frame offset X (A)", 1.0, 0.0),
    "OffsetY": ("frame offset Y (A)", 1.0, 0.0),
    "RangeX": ("scan range X (A)", 1.0, 0.02),
}


class OwnActions:
    """Times of the copilot's own scan starts / stops and the settings it wrote last."""

    def __init__(self):
        """Empty record."""
        self.starts = collections.deque(maxlen=400)
        self.stops = collections.deque(maxlen=400)
        self.settings = {}              # since the last hand-back
        self.last_bias_V = None         # kept over hand-backs: was the AFM mode the agent's own?

    def attach(self, gxsm):
        """Wrap startscan / stopscan / set of a GXSM connection object so that each call is recorded here.

        Args:
            gxsm (object): gxsm4process.gxsm_process instance (or a stand-in for tests).

        Returns:
            object: the same instance.
        """
        def wrap(name, note):
            """Replace gxsm.<name> by a recording version.

            Args:
                name (str): method name; ignored if the object has none.
                note (Callable): called with the same positional arguments before the original method.

            Returns:
                None.
            """
            fn = getattr(gxsm, name, None)
            if fn is None:
                return

            def call(*a, **k):
                """Record, then call the original method.

                Args:
                    *a: positional arguments of the original method.
                    **k: its keyword arguments.

                Returns:
                    Any: result of the original method.
                """
                note(*a)
                return fn(*a, **k)
            setattr(gxsm, name, call)
        wrap("startscan", lambda *a: self.starts.append(time.time()))
        wrap("stopscan", lambda *a: self.stops.append(time.time()))
        wrap("set", self._note_set)
        return gxsm

    def _note_set(self, ref=None, value=None, *_):
        """Remember a watched setting the copilot writes (non-numeric values are forgotten, not guessed).

        Args:
            ref (str | None, optional): remote id (see WATCHED_SETTINGS). Defaults to None.
            value (Any, optional): value written. Defaults to None.
            *_: further arguments of set(), ignored.

        Returns:
            None.
        """
        if ref in WATCHED_SETTINGS:
            try:
                self.settings[ref] = float(value)
                if ref == "dsp-fbs-bias":
                    self.last_bias_V = float(value)
            except (TypeError, ValueError):
                self.settings.pop(ref, None)
