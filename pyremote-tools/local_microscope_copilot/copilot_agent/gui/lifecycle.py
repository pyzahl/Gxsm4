"""copilot_agent/gui/lifecycle.py -- restart (re-exec with the same command line, same PID) or quit the Gradio GUI process

Moved out of microscope_gradio_agent.py (2026-12-21 restructure)."""
import os
import time


class GuiLifecycleMixin:
    """restart (re-exec with the same command line, same PID) or quit the Gradio GUI process"""

    def _gui_busy_reason(self):
        """Tell why the GUI process must not be restarted or quit right now.

        Returns:
            str | None: human-readable reason (an active Tip Tune Planner loop), or None if restart/quit is safe.
        """
        st = getattr(self, "tip_planner_state", {}) or {}
        if st.get("loop_active"):
            return "a Tip Tune Planner loop is active -- stop it first"
        return None

    def gui_restart(self, confirm):
        """Restart the GUI process in place (os.execv with the same interpreter and command line, same PID).

        The re-exec runs in a daemon thread after 1.5 s so this reply still reaches the browser. Does not touch gxsm4
        or the instrument.

        Args:
            confirm (bool): state of the "Confirm" checkbox; nothing happens unless True.

        Returns:
            str: Markdown status (asks for confirmation, refusal with the busy reason, or "Restarting ...").
        """
        import sys
        import threading
        if not confirm:
            return "Tick 'Confirm' first."
        busy = self._gui_busy_reason()
        if busy:
            return f"Refused: {busy}."

        def _go():
            """Wait 1.5 s, then replace the current process with a fresh one (same executable and sys.argv).

            Returns:
                None. (os.execv does not return on success.)
            """
            time.sleep(1.5)                       # let this reply reach the browser
            os.execv(sys.executable, [sys.executable] + sys.argv)
        threading.Thread(target=_go, daemon=True).start()
        return "Restarting the GUI with the same options... reload this page in about 10-20 s."

    def gui_quit(self, confirm):
        """Quit the GUI process (os._exit(0) from a daemon thread after 1.5 s). Does not touch gxsm4 or the instrument.

        Args:
            confirm (bool): state of the "Confirm" checkbox; nothing happens unless True.

        Returns:
            str: Markdown status (asks for confirmation, refusal with the busy reason, or "shutting down").
        """
        import threading
        if not confirm:
            return "Tick 'Confirm' first."
        busy = self._gui_busy_reason()
        if busy:
            return f"Refused: {busy}."

        def _go():
            """Wait 1.5 s so the reply reaches the browser, then terminate the process immediately with exit code 0.

            Returns:
                None. (os._exit does not return.)
            """
            time.sleep(1.5)
            os._exit(0)
        threading.Thread(target=_go, daemon=True).start()
        return "GUI is shutting down. Start it again with ./copilot_services.sh start gradio ..."


def build_lifecycle_controls(gr, backend):
    """Build the "GUI process: restart / quit" accordion and wire its buttons to the backend.

    Must be called inside an open Gradio Blocks context.

    Args:
        gr (module): the gradio module.
        backend (MicroscopeGradioBackend): backend object providing gui_restart / gui_quit (GuiLifecycleMixin).

    Returns:
        None.
    """
    with gr.Accordion("GUI process: restart / quit", open=False):
        gr.Markdown("Restart reloads all code (e.g. after an update) with the same start options "
                    "(HTTPS, host, port, auth). Does not touch gxsm4 or the instrument.")
        with gr.Row():
            lc_confirm = gr.Checkbox(value=False, label="Confirm")
            lc_restart = gr.Button("Restart GUI")
            lc_quit = gr.Button("Quit GUI", variant="stop")
        lc_msg = gr.Markdown()
    lc_restart.click(backend.gui_restart, lc_confirm, lc_msg)
    lc_quit.click(backend.gui_quit, lc_confirm, lc_msg)
