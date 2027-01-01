"""Offline tests of jobs in plain words (copilot_agent/job.py) and the model router: no GXSM, no model, no network.

Run from the project folder:  .venv/bin/python -m unittest tests.test_job -v"""
import tempfile
import time
import unittest
from unittest import mock

import spm_goals
from copilot_agent import job as J, model_router as M, sequence as S
from tests.test_safe_moves import Case

T = [{"id": "P7", "xy": [5, 5], "w": 60, "h": 60, "from": "candidate"},
     {"id": "#3", "xy": [10, 20], "w": 50, "h": 50, "from": "object"},
     {"id": "O1", "xy": [100, -50], "w": 50, "h": 40, "from": "mark"},
     {"id": "O2", "xy": [300, 80], "w": 50, "h": 50, "from": "mark"}]
CFG = {**M.DEFAULTS, "local": [{"model": "a", "host": "http://box:1"}],
       "external": {**M.DEFAULTS["external"], "auto": True, "min_gap_s": 0, "max_per_job": 3}}


class Words(unittest.TestCase):
    def test_sentences(self):
        for s, task, target in (
                ("See that STM feature as marked, scan, watch/prepare tip and get CO then adjust for AFM and get the best "
                 "possible clean AFM image", "afm_image", "O2"),
                ("make an AFM image of #3", "afm_image", "#3"), ("AFM of O1, 40 A, no tip work", "afm_image", "O1"),
                ("take a clean AFM image at (120, -35)", "afm_image", "xy"),
                ("I am setting up an AFM now, you may watch it later", "watch", None),
                ("watch my scan", "watch", None), ("get a good AFM image", "afm_image", None),
                ("AFM of #9", "afm_image", None), ("make coffee", "unclear", None)):
            c = J.rule_card(s, T)
            self.assertEqual((c["task"], c["target"]), (task, target), s)
            self.assertEqual(bool(c["question"]), task == "afm_image" and target is None, s)
        self.assertEqual(J.rule_card("AFM of O1, 40 A, no tip work", T)["size_A"], 40)
        self.assertFalse(J.rule_card("AFM of O1, 40 A, no tip work", T)["tip_work"])
        self.assertIsNone(J.rule_card("AFM of O1 at 0.1 A/px and -50 A", [])["target"])

    def test_model_cannot_invent(self):
        ok = {"task": "afm_image", "target": "O2"}
        self.assertEqual(J.check_card(ok, "AFM there", T), "")
        self.assertIn("invented", J.check_card({**ok, "target": "O9"}, "AFM there", T))
        self.assertIn("position", J.check_card({**ok, "target": "xy", "xy": [1, 2]}, "AFM at 1, 3", T))
        self.assertIn("size", J.check_card({**ok, "size_A": 60}, "AFM there", T))
        self.assertIn("unknown", J.check_card({"task": "pulse"}, "x", T))

    def test_spots(self):
        self.assertEqual(J.spots_for([0, 0], 50, 40), ([[0, 0]], 50))
        xy, s = J.spots_for([0, 0], 150, 60)
        self.assertEqual((len(xy), s), (2, 75))
        self.assertEqual(J.spots_for([0, 0], 600, 600), ([[0, 0]], 80))
        self.assertEqual(J.spots_for([0, 0], 150, 60, 40), ([[0, 0]], 40))

    def test_every_failure_has_known_options_and_lines(self):
        for _, _, o in J.FAILURES:
            self.assertTrue(set(o) <= set(J.OPTIONS))
        for why, k in (("Z not quiet: 0.6 A", "noise"), ("creep: after 6 frames: Z creep +40 pm/h", "creep"),
                       ("ringtest: NO RINGS: contrast flat", "no_rings"), ("no dF minimum / target known", "no_minimum"),
                       ("AFM image at -0.45 A: contrast 200 mHz, 4 lifts, stopped (current above 330 pA)", "current"),
                       ("you have control (x)", "operator"), ("something new", "unexpected")):
            self.assertEqual(J.classify(why)[0], k)


class Router(unittest.TestCase):
    def ask(self, local, external=None, hard=False, cfg=CFG, n=1, **k):
        calls = []

        def ext(p, i, t, what):
            calls.append((p, i))
            return external
        r = M.ModelRouter(cfg=lambda: cfg, local=local, external=ext, log=None, **k)
        q = {"job": "j", "kind": "x", "key": "choice", "hard": hard, "images": ["/a/b.png"], "names": ["secret_goal"],
             "prompt": lambda rev: f"{rev} /home/u/file.nc secret_goal a@b.cc", "check": lambda o: "" if o.get("choice") in "AB" else "bad"}
        for _ in range(n):
            out = r.ask(q)
        return out, calls

    def test_good_local_answer_stays_local(self):
        out, c = self.ask(lambda *a: {"choice": "A", "confidence": .9})
        self.assertEqual((out["by"], c), ("local a", []))

    def test_insufficient_local_goes_outside(self):
        good = {"choice": "B", "confidence": .8}

        def off(*a):
            raise OSError("no route")
        for local, why in ((lambda *a: {"choice": "A", "confidence": .3}, "confidence"),
                           (lambda *a: {"choice": "Z", "confidence": .9}, "bad"), (lambda *a: {"raw": "hm"}, "no JSON"),
                           (lambda *a: {"choice": "A", "confidence": .9, "need_help": True}, "not sure"),
                           (lambda e, p, i: {"choice": "A" if p.startswith("F") else "B", "confidence": .9}, "differs"),
                           (off, "not reachable")):
            out, c = self.ask(local, good)
            self.assertEqual(out["by"], "external model")
            self.assertIn(why, out["trail"][0])
            self.assertEqual(c[0][1], [])                                   # no such file
            for w in ("/home", "secret", "@"):
                self.assertNotIn(w, c[0][0])

    def test_hard_limits_and_off(self):
        out, c = self.ask(lambda *a: self.fail("local asked"), {"choice": "B", "confidence": .8}, hard=True, n=5)
        self.assertEqual((len(c), out["answer"]), (3, None))
        off = {**CFG, "external": {**CFG["external"], "auto": False}}
        out, c = self.ask(lambda *a: {}, {"choice": "B", "confidence": .8}, cfg=off)
        self.assertEqual((out["by"], c), ("coded rule", []))
        self.assertEqual(self.ask(lambda *a: {}, {"choice": "Z", "confidence": .8})[0]["answer"], None)

    def test_live_gxsm_has_priority(self):
        here = {**CFG, "local": [{"model": "a", "host": None}]}
        out, _ = self.ask(lambda *a: self.fail("loaded"), {"choice": "B", "confidence": 1}, cfg=here, resources=lambda n: "full")
        self.assertEqual(out["by"], "external model")


class Supervisor(Case):
    """The job on the real sequence runner; skills are replaced by results from a script."""

    def setUp(self):
        super().setUp()
        b = self.b
        self.t, self.fail_at, self.seen, self.asked = [time.time()], {}, [], []
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.notes = d.name + "/olli.md"
        self.state, self.afm, self.clicks = {"operator_targets": [{"id": "O1", "xy": [100, -50], "size_A": [50, 50]}]}, False, []
        b._ag_armed = b._ag_auto = b._ag_watch_on = True
        b._ag_afm_state = lambda: {"afm": self.afm}
        for p in (mock.patch.object(spm_goals, "load_state", lambda g: self.state),
                  mock.patch.object(spm_goals, "co_pick_count", lambda g, reset=False: {}),
                  mock.patch.object(J.JobMixin, "goal_targets_from_gxsm", lambda s, g: "", create=True),
                  mock.patch.object(J, "JOB_DIR", "/nonexistent/x"),
                  mock.patch.object(J.LIB, "NOTES_FILE", self.notes), mock.patch.object(J.LIB, "log_read", lambda *a: None), mock.patch.object(S, "CONTINUE_AFTER_S", 0),
                  mock.patch.object(J.time, "time", lambda: self.t[0])):
            p.start()
            self.addCleanup(p.stop)

        def plan(name, auto=True, kind="x", n=1):
            def build(*a, **k):
                def fn():
                    self.seen.append(name)
                    if kind == "afm_mode":
                        self.afm = True
                    w = self.pop(name)
                    return {"stop": w} if w else {"status": "ok"}
                b._agent_plan = {"kind": kind, "next": 0, "log": [], "goal": "g", "steps": [
                    {"title": name, "level": 2 if kind == "afm_mode" else 1, "auto": auto, "fn": fn} for _ in range(n)]}
                return name, ""
            return build
        b.agent_plan, b.agent_plan_co_pick = plan("zoom"), plan("copick")
        b._ag_step_tip_to_target = lambda c: {"status": "ok"}
        b._ag_step_afm_pixels = b._ag_step_z_approach = lambda: {"status": "ok"}

        def mode():
            self.seen.append("afm")
            w = self.pop("afm")
            self.afm = not w
            return {"stop": w} if w else {"status": "ok"}
        b._ag_step_afm_mode = mode

        def stm(arm):
            self.seen.append("stm")
            self.afm = False
            return "ok", ""
        b.agent_abort_to_stm = stm

        def start(kind, arg, keep):
            self.seen.append(kind + (f" {arg}" if arg else ""))
            w = self.pop(kind)
            self.lifts = 2 if w == "lifts" else 0
            w = None if w == "lifts" else w
            b._ag_job = {"on": False, "success": not w, "msg": w or "ok", "results": [{"h": -.45, "mol_Hz": .2, "lifts": self.lifts}]}
        b._ag_job_start, b._ag_job_tick = start, lambda: None
        b._ag_router_obj = type("R", (), {"ask": lambda _, q: (self.learned if q["kind"] == "learn" else self.asked).append(q)
                                                 or self.answer})()
        self.learned = []
        self.answer = {"answer": None, "by": "coded rule", "trail": ["x"]}

    def pop(self, k):
        v = self.fail_at.get(k) or []
        return v.pop(0) if v else None

    def go(self, text="AFM of the marked spot", n=400):
        m, ok = self.b.agent_job_command("g", text)
        self.assertIn("Job card", m)
        self.assertEqual(self.gx.calls, [])
        self.b.agent_job_command("g", "job go")
        return self.run_ticks(n)

    def run_ticks(self, n=400):
        o = self.b._ag_order
        for _ in range(n):
            self.t[0] += 10
            self.b._ag_order_tick()
            self.b._ag_seq_tick()
            a = o.get("ask")
            for _ in range(200):
                if not a or a["res"] is not None:
                    break
                time.sleep(.001)
            if o["state"] not in ("run", "asking"):
                break
        return o

    def test_straight_run_needs_no_click(self):
        o = self.go()
        self.assertEqual(o["state"], "done", o["log"])
        self.assertEqual(self.seen, ["copick", "zoom", "creep", "quiet", "afm", "ring_test", "afm_image 50", "stm"])
        self.assertFalse(o["approved"])
        self.assertEqual(self.asked, [])

    def test_known_co_skips_the_pickup(self):
        self.state["co_tip"] = True
        self.go()
        self.assertNotIn("copick", self.seen)

    def test_consent_only_for_the_afm_steps_of_the_job(self):
        b, s = self.b, {"title": "x", "level": 2, "auto": False}
        b._agent_plan = {"kind": "afm_mode", "steps": [s], "next": 0}
        self.assertFalse(b._ag_step_auto(s))
        sq = {"items": ["afm"], "i": 0}
        b._ag_order, b._ag_seq = {"state": "run", "approved": True, "sq": sq, "goal": "g", "log": []}, sq
        self.assertTrue(b._ag_step_auto(s))
        for kind in ("tip_tune", "hyperjump", "co_reconfigure"):
            b._agent_plan["kind"] = kind
            self.assertFalse(b._ag_step_auto(s))
        b._agent_plan["kind"] = "afm_mode"
        self.assertFalse(b._ag_step_auto({**s, "auto": "dip"}))
        b._ag_seq = dict(sq)                                                 # the operator's own sequence
        self.assertFalse(b._ag_step_auto(s))
        b._ag_seq, b._ag_takeover = sq, {"why": "x"}
        self.assertFalse(b._ag_step_auto(s))

    def test_failures_rule_then_model(self):
        self.fail_at, self.b._ag_dip_auto = {"ring_test": ["NO RINGS: flat", "NO RINGS: flat"]}, True
        self.answer = {"answer": {"choice": "copick", "why": "CO lost"}, "by": "external model", "trail": []}
        o = self.go("prepare the tip, then AFM of the marked spot")
        self.assertEqual(o["state"], "done", o["log"])
        self.assertEqual(len(self.asked), 1)                                 # first failure: coded rule
        self.assertEqual(self.seen.count("copick"), 2)
        self.assertTrue(any("external model" in x for x in o["log"]))
        N = {n["text"][:36]: n["text"] for n in J.LIB.read_notes()}           # it counted what helped and what did not
        self.assertTrue(any("'retry'" in t and "did not help" in t for t in N.values()), N)
        self.assertTrue(any("'copick'" in t and "finished AFM image" in t for t in N.values()), N)
        q = self.asked[0]
        self.assertIn("CO", q["know"])
        self.assertNotIn("own notes", q["know"])
        i = [k for k, x in enumerate(self.seen) if x == "ring_test"]
        self.assertEqual([self.seen[k + 1] for k in i[:2]], ["stm", "stm"])   # back to STM before anything else

    def test_noise_waits_and_goes_on(self):
        self.fail_at = {"afm": ["Z is not quiet"]}
        t0 = self.t[0]
        o = self.go()
        self.assertEqual(o["state"], "done")
        self.assertGreater(self.t[0] - t0, J.WAIT_S)
        self.assertEqual(self.seen.count("afm"), 2)                            # no blind repeat of a stopped step

    def test_model_answer_outside_the_options_is_not_used(self):
        self.fail_at = {"ring_test": ["NO RINGS", "NO RINGS"]}
        self.answer = {"answer": {"choice": "pulse"}, "by": "x", "trail": []}
        self.assertEqual(self.go()["state"], "done")
        self.assertEqual(self.seen.count("copick"), 2)

    def test_gives_up_in_stm(self):
        self.fail_at = {"ring_test": ["NO RINGS"] * 20}
        o = self.go()
        self.assertEqual((o["state"], self.afm, o["approved"]), ("failed", False, False))
        self.assertLess(self.seen.count("ring_test"), 6)
        self.fail_at = {"zoom": ["strange thing"] * 20}
        self.b._ag_order = None
        self.assertEqual(self.go()["state"], "failed")

    def test_guard_stop_makes_the_image_smaller(self):
        self.fail_at = {"afm_image": ["AFM image: stopped (current above 330 pA)"]}
        self.assertEqual(self.go()["state"], "done")
        self.assertIn("afm_image 30", self.seen)

    def test_lifts_repeat_once(self):
        self.fail_at = {"afm_image": ["lifts", "lifts"]}
        o = self.go()
        self.assertEqual((o["state"], len(o["results"])), ("done", 2), o["log"])

    def test_takeover_holds_and_resume_starts_over(self):
        self.b.agent_job_command("g", "AFM of the marked spot")
        self.b.agent_job_command("g", "job go")
        o = self.run_ticks(6)
        self.b._ag_latch("a scan was started, not by the agent")
        n = len(self.seen)
        self.run_ticks(20)
        self.assertEqual((o["state"], len(self.seen)), ("hold", n))
        self.assertIsNotNone(self.b._ag_takeover)                              # the job never hands back by itself
        self.afm = True
        self.b.agent_job_command("g", "job resume")
        self.run_ticks()
        self.assertEqual((o["state"], self.seen[n]), ("done", "stm"), o["log"])

    def test_pause_and_own_line_hold(self):
        for act in (lambda: self.b.agent_pause(), lambda: self.b.agent_seq_command("g", "seq cancel"),
                    lambda: self.b.agent_seq_command("g", "stm")):
            self.b._ag_order, self.b._ag_seq = None, None
            self.b._ag_armed = self.b._ag_auto = True
            self.b.agent_job_command("g", "AFM of the marked spot")
            self.b.agent_job_command("g", "job go")
            self.run_ticks(3)
            act()
            self.assertEqual(self.run_ticks(5)["state"], "hold")

    def test_go_needs_the_switches(self):
        self.b._ag_armed = False
        self.b.agent_job_command("g", "AFM of the marked spot")
        self.assertIn("Not started", self.b.agent_job_command("g", "job go")[0])
        self.assertEqual(self.b._ag_order["state"], "ready")

    def test_unclear_sentence_asks_the_model(self):
        self.answer = {"answer": {"task": "afm_image", "target": "O1", "question": ""}, "by": "local a", "trail": []}
        m, _ = self.b.agent_job_command("g", "have a closer look with bonds at my favourite thing")
        self.assertIn("ask the model", m)
        o = self.run_ticks(5)
        self.assertEqual((o["state"], o["spots"]), ("ready", [[100.0, -50.0]]))
        self.assertEqual(self.seen, [])

    def test_watch_only_looks(self):
        b = self.b
        b._ag_armed = b._ag_auto = False
        b._ag_latch("operator")
        b.agent_job_command("g", "I am setting up an AFM now, watch it")
        st = b._ag_live_state()
        st.update(scanning=True, rows=40, ny=500, afm={"lift_pct": 1.5, "lift_max_A": .2, "dF_contrast_Hz": [-3, -2.5]})
        for _ in range(200):
            self.t[0] += 10
            b._ag_order_tick()
        st["scanning"] = False
        b._ag_order_tick()
        o = b._ag_order
        self.assertEqual((o["state"], self.seen, self.gx.calls), ("done", [], []))
        self.assertIn("lifted the tip", " ".join(o["log"]))
        self.assertIsNotNone(b._ag_takeover)


if __name__ == "__main__":
    unittest.main()
