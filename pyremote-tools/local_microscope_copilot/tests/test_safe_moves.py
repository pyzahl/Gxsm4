"""Offline tests of the safe moves and the operator takeover (package P1, copilot_agent/handover.py).

No instrument: a fake GXSM stands in for the PySHM connection and a temporary file for the gxsm event log.
Run from the project folder:  .venv/bin/python -m unittest tests.test_safe_moves -v"""
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)

import gxsm4process  # noqa: E402

import spm_goals as G  # noqa: E402
import spm_navigation as N  # noqa: E402
from copilot_agent import AgentExecutorMixin, AgentLiveMixin  # noqa: E402
from copilot_agent import handover as H  # noqa: E402
from microscope_actions import MicroscopeActionRunner  # noqa: E402

START = {"RangeX": 400.0, "RangeY": 400.0, "PointsX": 400, "PointsY": 400, "Rotation": 30.0, "ScanX": 0.0,
         "ScanY": 0.0, "OffsetX": 100.0, "OffsetY": -50.0, "dsp-adv-scan-slope-x": 0, "dsp-adv-scan-slope-y": 0,
         "dsp-fbs-bias": 0.1, "dsp-fbs-mx0-current-set": 0.01, "dsp-fbs-mx0-current-level": 0.0}


class FakeGxsm:
    """GXSM stand-in: settings, tip position, scan state; writes the event log like gxsm4."""

    def __init__(self, log):
        self.v, self.log, self.calls = dict(START), log, []
        self.scanning, self.refuse_move = False, False

    def write_log(self, text, t=None):
        with open(self.log, "a") as f:
            f.write(time.strftime("%a %b %d %H:%M:%S %Y", time.localtime(t or time.time())) + "   " + text + "\n")

    def get(self, ref):
        mon = {"dsp-GVP-XS-MONITOR": "ScanX", "dsp-GVP-YS-MONITOR": "ScanY"}
        return self.v.get(mon.get(ref, ref), 0.0)

    def set(self, ref, value):
        self.calls.append(("set", ref, value))
        if ref in ("ScanX", "ScanY") and self.refuse_move:
            return
        self.v[ref] = float(value)

    def moveto_scan_xy(self, x, y):
        if self.refuse_move:
            return -1
        self.v["ScanX"], self.v["ScanY"] = x, y
        return 0

    def startscan(self):
        self.scanning = True
        self.write_log("*StartScan : xp_srcs: 10F14")

    def stopscan(self):
        if self.scanning:
            self.write_log("*EndOfScan : interrupted : ")
        self.scanning = False

    def action(self, name):
        self.calls.append(("action", name))

    def rtquery(self, _):
        return [0, 0, 1 if self.scanning else 0]

    def get_dimensions(self, _):
        return [400, 400, 1, 1]


class Backend(AgentExecutorMixin, AgentLiveMixin):
    """The agent mixins on a fake instrument; the GVP execution only counts dips."""

    def __init__(self, gx):
        self.runner = MicroscopeActionRunner(gxsm=gx, dry_run=False)
        self.runner._ch = lambda c=None: 0
        self.gx, self.dips, self.control_level, self.ledger = gx, 0, 2, []
        self.microscope_operation_owner = None

    def scan_is_busy_report(self):
        return {"busy": self.gx.scanning, "reason": "scan"}

    def require_control_level(self, n, _):
        return None if self.control_level >= n else {"blocked": 1}

    def require_arm(self, arm, _):
        return None if arm else {"cancelled": 1}

    def run_microscope_operation(self, _, fn, blocking=False):
        return fn()

    def controller_default(self, _, default):
        return default

    def safety_limits(self):
        return {"gvp_execute_extra_confirmation": "x"}

    def execute_loaded_gvp_with_plot(self, *a, **k):
        self.dips += 1
        return None, {"analysis": {}}

    def _ag_ledger(self, rec, goal=None):
        self.ledger.append(rec)


class Case(unittest.TestCase):
    """Fake instrument, no waiting (time.sleep), own event log."""

    def setUp(self):
        fd, self.log = tempfile.mkstemp(suffix=".log")
        os.close(fd)
        self.addCleanup(os.remove, self.log)
        real = H.read_scan_events
        for p in (mock.patch.object(H, "read_scan_events", lambda path=None: real(self.log)),
                  mock.patch.object(gxsm4process, "gxsm_process", side_effect=AssertionError("live GXSM!")),
                  mock.patch("microscope_actions.time.sleep"), mock.patch("copilot_agent.skills.tip.time.sleep")):
            p.start()
            self.addCleanup(p.stop)
        self.gx = FakeGxsm(self.log)
        self.b = Backend(self.gx)
        self.b._ag_handback()
        self.b._ag_handback_t -= 5            # the log has 1 s resolution

    def dip_plan(self, site=(100.0, -50.0), goal=None):
        b = self.b
        P = [{"title": "Stop", "level": 1, "auto": True, "fn": b._ag_step_stop},
             {"title": "Move", "level": 1, "auto": True, "fn": b._ag_step_tip_to_center},
             {"title": "DIP", "level": 1, "auto": "dip", "own_lock": True,
              "fn": lambda: b._ag_step_exec_dip(30.0, site, goal)}]
        b._agent_plan = {"kind": "tip_tune", "steps": P, "next": 0, "log": []}
        b._ag_dip_auto = True


class Moves(Case):
    """A move that did not arrive never leads to a dip."""

    def test_good_move_dips_once(self):
        self.dip_plan()
        msg, _ = self.b.agent_exec_next(True, True)
        self.assertEqual((self.b.dips, self.b._agent_plan["next"]), (1, 3), msg)

    def test_refused_move_stops_before_dip(self):
        self.gx.v["ScanX"], self.gx.refuse_move = 120.0, True
        self.dip_plan()
        msg, _ = self.b.agent_exec_next(True, True)
        self.assertEqual((self.b.dips, self.b._agent_plan["next"]), (0, 1), msg)
        self.assertIn("did not arrive", msg)

    def test_all_three_move_steps_stop(self):
        self.gx.v["ScanX"], self.gx.refuse_move = 120.0, True
        for r in (self.b._ag_step_tip_to_center(), self.b._ag_step_tip_to_world((110.0, -50.0)),
                  self.b._ag_step_tip_to_target((110.0, -50.0))):
            self.assertIn("stop", r)

    def test_executor_stops_on_unverified_status(self):
        self.b._agent_plan = {"kind": "x", "next": 0, "log": [], "steps": [
            {"title": "a", "level": 1, "auto": True, "fn": lambda: {"status": "unverified"}}]}
        self.b.agent_exec_next(True, True)
        self.assertEqual(self.b._agent_plan["next"], 0)

    def test_moveto_minus_one_raises(self):
        self.assertEqual(self.b.runner.move_to(5, 5).status, "ok")
        self.gx.refuse_move = True
        with self.assertRaises(RuntimeError):
            self.b.runner.move_to(9, 9)

    def test_tip_moved_after_the_move_step(self):
        self.gx.v["ScanX"] = 40.0
        r = self.b._ag_step_exec_dip(30.0, (100.0, -50.0))
        self.assertIn("40 A from the planned site", r["stop"])
        self.assertEqual(self.b.dips, 0)

    def test_rotation_is_used(self):
        self.gx.v["ScanX"] = 100.0            # 30 deg: world = offset + (86.6, -50)
        self.assertNotIn("stop", self.b._ag_dip_position_check((186.6, -100.0)))
        self.assertIn("stop", self.b._ag_dip_position_check((186.6, 0.0)))

    def test_unreadable_or_missing_refuses(self):
        self.assertIn("stop", self.b._ag_step_exec_dip(30.0))
        for bad in (None, float("nan")):
            self.gx.v["ScanX"] = bad
            self.assertIn("stop", self.b._ag_step_exec_dip(30.0, (100.0, -50.0)))
        self.assertEqual(self.b.dips, 0)

    def test_spacing_rules_at_the_tip(self):
        def run(cands, led):
            with mock.patch.object(G, "assess", lambda g: {"candidates": cands}), \
                    mock.patch.object(G, "load_state", lambda g: {}), mock.patch.object(G, "ledger", lambda g: led):
                return self.b._ag_dip_position_check((100.0, -50.0), "g")
        self.assertNotIn("stop", run([{"xy": [450, -50]}], []))
        self.assertIn("candidate", run([{"xy": [300, -50]}], [])["stop"])
        self.assertIn("earlier dip", run([], [{"kind": "tip_tune_dip", "xy": [110, -50], "t": time.time()}])["stop"])
        with mock.patch.object(G, "assess", side_effect=OSError("x")):
            self.assertIn("stop", self.b._ag_dip_position_check((100.0, -50.0), "g"))


class Takeover(Case):
    """The operator's scan starts, stops and settings pause the agent; its own do not."""

    def run_dip(self):
        self.dip_plan()
        return self.b.agent_exec_next(True, True)[0]

    def test_operator_start_pauses_until_handback(self):
        self.gx.write_log("*StartScan : by hand")
        self.gx.scanning = True
        msg = self.run_dip()
        self.assertIn("PAUSED", msg)
        self.assertTrue(self.gx.scanning, "the operator's scan must not be stopped")
        self.assertEqual((self.b.dips, self.gx.calls), (0, []))
        self.assertIn("PAUSED", self.b.agent_exec_next(True, True)[0])       # stays latched
        self.gx.scanning = False
        self.b._ag_handback()
        self.assertNotIn("PAUSED", self.b.agent_exec_next(True, True)[0])
        self.assertEqual(self.b.dips, 1)

    def test_click_hands_back(self):
        self.gx.write_log("*StartScan : by hand")
        self.gx.write_log("*EndOfScan : OK : ")
        self.assertIn("PAUSED", self.run_dip())
        self.b.agent_exec_click(True, True)
        self.assertEqual(self.b.dips, 1)

    def test_own_start_and_stop_do_not_pause(self):
        gx = self.b.runner.connect()
        gx.startscan()
        gx.stopscan()
        self.assertNotIn("PAUSED", self.run_dip())

    def test_operator_stop_of_agent_scan(self):
        self.b.runner.own_actions.starts.append(time.time() - 60)
        self.gx.write_log("*StartScan : agent", time.time() - 60)
        self.b._ag_handback_t = time.time() - 90
        self.gx.write_log("*EndOfScan : interrupted : ")
        self.assertIn("stopped", self.b._ag_check_takeover())

    def test_second_start_right_after_own_start(self):
        t = time.time()
        ev = H.label_scan_events([(t, "start"), (t + 7, "interrupted"), (t + 15, "start")], [t - 0.5], [])
        self.assertEqual([e[2] for e in ev], [True, False, False])

    def test_repeat_mode_is_nobodys_action(self):
        t = time.time()
        ev = H.label_scan_events([(t - 90, "start"), (t - 5, "end"), (t - 3, "start")], [], [])
        self.assertEqual(ev[-1][1:], ("repeat", False))
        ev = H.label_scan_events([(t - 90, "start"), (t - 5, "end"), (t - 3, "start")], [t - 90], [])
        self.assertEqual(ev[-1][1:], ("repeat", True))
        ev = H.label_scan_events([(t - 90, "start"), (t - 9, "interrupted"), (t - 8, "start")], [t - 90], [])
        self.assertEqual(ev[-1][1:], ("start", False))

    def test_setting_changed_by_operator(self):
        self.b._ag_set("dsp-fbs-bias", 0.1)
        self.b._ag_set("OffsetX", 100.0)
        self.assertIsNone(self.b._ag_check_takeover(settings=True))
        self.gx.v["OffsetX"] = 130.0
        self.assertIn("frame offset X", self.b._ag_check_takeover(settings=True))

    def test_tick_only_when_driving_and_level_sequence(self):
        self.gx.write_log("*StartScan : by hand")
        self.assertIsNone(self.b._ag_takeover_tick(False))
        self.b._ag_seq = {"waiting": "level check needs a running scan"}
        self.assertIsNone(self.b._ag_takeover_tick(True))
        self.b._ag_seq, self.b._ag_handback_t = None, time.time() - 5
        self.assertIn("PAUSED", self.b._ag_takeover_tick(True))
        self.assertIsNone(self.b._ag_takeover_tick(True))                    # told once

    def test_blocked_sequence_waits_for_resume(self):
        self.b._ag_seq = {"goal": None, "items": ["stop"], "args": [""], "i": 0, "t_tick": 0, "blocked": None}
        self.b._ag_armed = self.b._ag_auto = True
        self.b._ag_latch("test")
        self.assertIn("seq resume", self.b._ag_seq_tick())
        self.assertTrue(self.b._ag_seq["blocked"])


class SessionEnd(Case):
    """The session end stops only what is the agent's own."""

    def setUp(self):
        super().setUp()
        self.aborts = 0

        def abort(arm):
            self.aborts += 1
            return "ok", ""
        self.b.agent_abort_to_stm = abort

    def test_parse(self):
        now = time.mktime((2026, 12, 31, 23, 0, 0, 0, 0, -1))
        self.assertEqual(H.parse_session_end("23:30", now) - now, 1800)
        self.assertEqual(H.parse_session_end("01:00", now) - now, 7200)
        self.assertIsNone(H.parse_session_end(" "))
        self.assertIn("not understood", self.b.agent_set_session_end("25:99"))

    def test_own_scan_ends(self):
        self.b.runner.connect().startscan()
        self.b._ag_session_end()
        self.assertEqual(self.aborts, 1)
        self.assertTrue(self.b._ag_takeover)

    def test_operator_scan_is_left_alone(self):
        self.gx.write_log("*StartScan : by hand")
        self.b._ag_session_end()
        self.assertEqual(self.aborts, 0)

    def test_agent_scan_the_operator_adjusted_is_left_alone(self):
        self.b._ag_set("dsp-fbs-bias", 0.1)
        self.b.runner.connect().startscan()
        self.gx.v["dsp-fbs-bias"] = 0.05
        self.b._ag_session_end()
        self.assertEqual(self.aborts, 0)

    def test_own_afm_mode_ends_also_after_a_click(self):
        self.b._ag_set("dsp-fbs-bias", 0.001)
        self.b._ag_handback()
        self.b._ag_session_end()
        self.assertEqual(self.aborts, 1)

    def test_operator_afm_mode_is_left_alone(self):
        self.gx.v["dsp-fbs-bias"] = 0.001
        self.b._ag_session_end()
        self.assertEqual(self.aborts, 0)

    def test_no_dip_shortly_before_the_end(self):
        self.b._ag_session_end_t = time.time() + 100
        self.dip_plan()
        msg, _ = self.b.agent_exec_next(True, True)
        self.assertEqual((self.b.dips, self.b._agent_plan["next"]), (0, 2), msg)

    def test_thread_acts_once(self):
        self.b._ag_session_end_t = time.time() - 1
        self.b.runner.connect().startscan()
        self.b._ag_session_loop()
        self.assertEqual((self.aborts, self.b._ag_session_end_t), (1, None))


if __name__ == "__main__":
    unittest.main()
