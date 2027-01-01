"""Offline tests of the library (sections, look-up, own notes) and of what may leave the lab: no model, no network, no GXSM.

Run from the project folder:  .venv/bin/python -m unittest tests.test_library -v"""
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

import spm_goals as G
import spm_library as L
from copilot_agent import AgentLoopMixin, model_router as M


class Base(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.d = d.name
        for p in (mock.patch.object(L, "NOTES_FILE", self.d + "/notes/olli.md"), mock.patch.object(G, "EXTERNAL_LOG", self.d + "/ext.jsonl"),
                  mock.patch.object(G, "EXTERNAL_PICTURES", self.d + "/pics"), mock.patch.object(G, "CONFIG_FILE", self.d + "/c.json")):
            p.start()
            self.addCleanup(p.stop)
        shutil.copy(os.path.join(L.HERE, "local_microscope_copilot_config.json"), self.d + "/c.json")


class Sections(Base):
    def test_every_section_has_a_topic_or_says_none(self):
        S = L.sections(substrate="Au(111)")
        self.assertGreater(len(S), 30)
        for t in L.TOPICS:
            self.assertTrue([s for s in S if t in s["topics"] and s["key"]], t)
        self.assertTrue(all("topics:" not in s["text"] for s in S))

    def test_selection_is_whole_and_relevant(self):
        t = L.select(("co", "tip"), 15000, substrate="Au(111)")
        for w in ("Operator rules", "Getting and keeping a CO tip", "Tip diagnostics: Key points", "Substrate: Au(111)", "Learned facts"):
            self.assertIn(w, t)
        for s in L.sections(substrate="Au(111)"):
            head = f"### {s['title']}: {s['head']} ("
            if head in t:
                self.assertIn(s["text"], t)
        for b in (0, 3000, 9000):
            self.assertLessEqual(len(L.select(("afm",), b, rules=False).split("Not included here")[0]), b + 1)
        self.assertNotIn("Substrate: Au", L.select(("co",), 40000, substrate="Ag(111)"))

    def test_model_chooses_and_searches(self):
        S = L.sections()
        want = next(s for s in S if s["head"].startswith("Double tip"))
        asked = []

        def ask(p):
            asked.append(p)
            return {"read": [want["id"], "k999", 3], "search": "", "again": False}
        t, note = L.consult(ask, "Is it double?", ("explore",), 9000)
        self.assertIn(want["text"], t)
        self.assertIn("Double tip", note)
        self.assertIn("instructions.md", t)
        self.assertEqual(len(asked), 1)
        L.add_note("Blue spots may be water on the sample.", "explore", "t")
        t, note = L.consult(lambda p: {"read": [], "search": "xenon hyperjump", "again": True}, "?", ("tip",), 12000)
        self.assertIn("Hyperjump", t)
        with mock.patch.object(L, "_records", lambda g: [("notebook.md", "## day\nthe zebra pattern came from the fan\n" + "x\n" * 999)]):
            t, note = L.consult(lambda p: {"read": [], "search": "zebra", "again": False}, "?", ("tip",), 12000, goal="g")
        self.assertIn("zebra pattern came", t)
        self.assertIn("not a rule", t)

    def test_bad_lookup_falls_back(self):
        def bad(p):
            raise OSError("no model")
        for ask in (bad, lambda p: {"raw": "hm"}, lambda p: {"read": "all"}, lambda p: []):
            t, note = L.consult(ask, "x", ("tip",), 9000)
            self.assertIn("coded choice", note)
            self.assertIn("Tip diagnostics: Key points", t)


class Notes(Base):
    def test_life_of_a_note(self):
        n, how = L.add_note("A slow filter may hide small steps.", "afm", "job 1")
        self.assertEqual((n, how), (1, "new"))
        self.assertEqual(L.add_note("A slow filter may hide small steps", "afm", "job 1")[1], "known")
        self.assertEqual(L.add_note("A slow filter may hide small steps", "afm", "job 2"), (1, "seen again"))
        self.assertIn("not confirmed", L.select(("afm",), 20000))
        L.set_note(1, "ok")
        self.assertIn("confirmed by the operator, seen 2x", L.select(("afm",), 20000))
        L.set_note(1, "wrong")
        self.assertNotIn("slow filter may hide", L.select(("afm",), 20000) + G.knowledge_text())
        self.assertEqual(L.add_note("A slow filter may hide small steps", "afm", "job 3"), (1, "known"))

    def test_invented_numbers_and_topics_are_refused(self):
        self.assertIsNone(L.add_note("Wait 45 minutes after a move.", "afm", "m", facts="waited 20 minutes")[0])
        self.assertTrue(L.add_note("Wait 20 minutes after a move.", "afm", "m", facts="waited 20 minutes")[0])
        self.assertIsNone(L.add_note("This is a good lesson.", "coffee", "m")[0])
        self.assertEqual(L.note_from_answer({"note": None}, "", "m"), (None, ""))

    def test_same_words_other_number_is_another_note(self):
        L.add_note("The ring test needs 20 minutes here.", "afm", "a")
        self.assertEqual(L.add_note("The ring test needs 30 minutes here.", "afm", "b"), (2, "new"))

    def test_limit_and_separators(self):
        with mock.patch.object(L, "MAX_NEW_NOTES", 3):
            L.add_note("Confirmed fact that stays | forever here.", "tip", "a|b", status="ok")
            for w in ("apples are not useful today", "strong wind shakes the building", "quiet evenings are the best time",
                      "the pump was louder yesterday"):
                self.assertTrue(L.add_note(w, "tip", "x")[0])
        T = [n["text"] for n in L.read_notes()]
        self.assertEqual(len(T), 4)
        self.assertIn("Confirmed fact that stays / forever here.", T)
        self.assertNotIn("apples are not useful today", T)

    def test_commands(self):
        c = AgentLoopMixin.agent_library_command
        self.assertIn("n1 under 'co'", c("note co: The CO flips at high bias sometimes."))
        self.assertIn("confirmed", c("notes"))
        self.assertIn("wrong", c("note wrong n1"))
        for t in ("afm here", "P3", "zoom 1 2", "notebook is full", "confidentially speaking"):
            self.assertEqual(c(t), "")
        self.assertIn("ON", c("confidential on"))
        self.assertTrue(G.confidential())
        self.assertIn("off", c("confidential off"))


class Outside(Base):
    def setUp(self):
        super().setUp()
        self.pic = self.d + "/sample_name.png"
        with open(self.pic, "wb") as f:
            f.write(b"png")
        self.sent = []

        def run(cmd, input=None, **k):
            self.sent.append(input)
            return subprocess.CompletedProcess(cmd, 0, json.dumps({"result": '{"choice": "a", "confidence": 1}'}), "")
        for p in (mock.patch("subprocess.run", run), mock.patch.object(G, "claude_cli", lambda lm=None: "/bin/true"),
                  mock.patch("urllib.request.urlopen", lambda *a, **k: self.fail("network"))):
            p.start()
            self.addCleanup(p.stop)
        self.q = {"job": "J1", "kind": "noise", "hard": True, "images": [self.pic], "check": lambda o: "", "prompt": lambda r: "why?",
                  "know": L.select(("afm",), 9000, notes=False, rules=False)}

    def test_everything_sent_is_written_down(self):
        r = M.ModelRouter(log=None).ask(self.q)
        self.assertEqual((r["by"], r["sent"]), ("external model", 1))
        with open(G.EXTERNAL_LOG) as f:
            x = json.loads(f.readline())
        self.assertEqual(x["what"], "job J1: noise")
        self.assertTrue(os.path.exists(os.path.join(G.EXTERNAL_PICTURES, x["pictures"][0]["file"])))
        self.assertNotIn("sample_name", self.sent[0])
        self.assertIn("1 picture(s)", G.external_summary())

    def test_no_log_no_sending(self):
        with mock.patch.object(G, "EXTERNAL_LOG", "/nonexistent/dir/x"):
            self.assertIsNone(M.ModelRouter(log=None).ask(self.q)["answer"])
        self.assertEqual(self.sent, [])

    def test_confidential_closes_every_way_out(self):
        G.confidential(True)
        self.assertIsNone(G.large_model_status()[0])
        for f in (lambda: G._large_llm("x"), lambda: G._claude_code_llm({}, "x"), lambda: M.ask_external("x", [self.pic])):
            self.assertRaises(RuntimeError, f)
        self.assertFalse(G.test_large_model()[0])
        for cfg in (M.config, lambda: {**M.config(), "confidential": False}):
            self.assertIsNone(M.ModelRouter(log=None, cfg=cfg).ask(self.q)["answer"])
        self.assertEqual(self.sent, [])
        self.assertFalse(os.path.exists(G.EXTERNAL_LOG))

    def test_switch_changes_one_line(self):
        with open(G.CONFIG_FILE) as f:
            a = f.read().splitlines()
        G.confidential(True)
        with open(G.CONFIG_FILE) as f:
            b = f.read().splitlines()
        self.assertEqual(sum(x != y for x, y in zip(a, b)), 1)
        with open(G.CONFIG_FILE, "w") as f:
            f.write("{broken")
        self.assertTrue(G.confidential())

    def test_lookup_only_for_the_local_model(self):
        L.add_note("Zebra stripes may come from the fan.", "afm", "t")
        seen = []
        cfg = {**M.DEFAULTS, "local": [{"model": "a", "host": "http://box:1"}]}
        q = {**self.q, "hard": False, "key": "choice", "lookup": lambda ask: (ask("pick"), "Zebra stripes")[1], "local_only": True}
        r = M.ModelRouter(log=None, cfg=lambda: cfg, local=lambda e, p, i=(): seen.append(p) or {"choice": "a", "confidence": 1}).ask(q)
        self.assertEqual((r["by"], len(seen)), ("local a", 3))
        self.assertTrue(seen[1].startswith("Zebra") and seen[2].startswith("Zebra"))
        self.assertNotIn("Zebra", self.q["know"])


if __name__ == "__main__":
    unittest.main()
