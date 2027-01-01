"""Offline tests of the adaptive AFM jobs (copilot_agent/skills/adaptive.py): a fake GXSM with a simulated tip.

Run from the project folder:  .venv/bin/python -m unittest tests.test_adaptive -v"""
import time
import unittest
from unittest import mock

import numpy as np

from copilot_agent.skills import adaptive as A
from copilot_agent.sequence import parse_sequence, sequence_commands, sequence_guards
from tests.test_safe_moves import Case

# measured approach 2027-01-01 00:32: dF (Hz) per 0.1 A
CURVE = [-3.51, -3.63, -3.81, -4.02, -4.15, -4.37, -4.66, -4.96, -5.18, -5.52, -5.88, -6.23, -6.58, -6.88, -7.0, -7.18,
         -7.24, -6.64, -6.71, -6.02, -5.14, -4.22]
ZREF, LEVEL, BIAS = "dsp-adv-dsp-zpos-ref", "dsp-fbs-mx0-current-level", "dsp-fbs-bias"
Z0 = -329.8


def res(h, mol, lifts=0, close=0.1, coh=0.9):
    return {"h": h, "mol_Hz": mol, "lifts": lifts, "close": close, "coherence": coh}


class Pure(unittest.TestCase):
    def test_minimum(self):
        tr = [(-0.1 * (i + 1), f) for i, f in enumerate(CURVE)]
        n = next(i for i in range(1, len(tr) + 1) if A.minimum_passed(tr[:i]))
        self.assertAlmostEqual(A.df_minimum(tr[:n])[0], -1.7)
        self.assertLessEqual(n, 20)
        self.assertFalse(A.minimum_passed([(-0.1 * i, -3 - 0.1 * i) for i in range(1, 25)]))    # no turn
        noisy = [(-0.1 * (i + 1), f) for i, f in enumerate(CURVE[:12])]
        noisy[9] = (-1.0, -9.0)                                                 # one wild reading
        self.assertFalse(A.minimum_passed(noisy[:11]))

    def test_choice_on_the_real_series(self):
        good = [res(0, .119), res(-.15, .137), res(-.3, .162), res(-.45, .213)]     # #2510-2513
        self.assertEqual(A.ring_choice(good)[0], -.45)
        self.assertIsNone(A.ring_choice([res(0, .116), res(-.15, .124)])[0])        # #2480/81: no rings
        self.assertIsNone(A.ring_choice([res(0, .328, close=.84)])[0])              # #2477: too close
        self.assertEqual(A.ring_choice(good[:3] + [res(-.45, .3, lifts=1)])[0], -.3)

    def test_creep(self):
        rng = np.random.default_rng(1)
        from scipy.ndimage import gaussian_filter as gf
        s = gf(rng.normal(size=(330, 330)), 4) * 12
        tilt = np.arange(300)[:, None] * 0.002
        a = {"z": s[10:310, 10:310] + tilt, "ox": 0, "oy": 0, "r": 300.0, "t": 0.0}
        b = {"z": s[13:313, 8:308] + tilt + 0.5, "ox": 0, "oy": 0, "r": 300.0, "t": 3600.0}
        r = A.creep_between(a, b)
        self.assertAlmostEqual(r["mean_pm_h"], 50, delta=3)
        self.assertEqual(r["shift_A"], [2.0, 3.0])
        self.assertIn("error", A.creep_between(a, dict(b, z=gf(rng.normal(size=(300, 300)), 4) * 12)))

    def test_table(self):
        c, problems = sequence_commands()
        self.assertEqual(problems, [])
        for k in ("quiet", "creep", "ringtest", "afmimage"):
            self.assertIn(k, c)
        self.assertEqual(sequence_guards()["max_below_min_A"], 0.45)
        self.assertEqual(parse_sequence("zoom 97 -110 50; creep; quiet; afm; ringtest; afmimage 50; stm")[0],
                         ["zoom", "creep", "quiet", "afm", "ringtest", "afmimage", "stm"])


class Jobs(Case):
    """The state machines on a simulated tip."""

    def setUp(self):
        super().setUp()
        for m in ("afm", "adaptive", "scan"):
            p = mock.patch(f"copilot_agent.skills.{m}.time.sleep")
            p.start()
            self.addCleanup(p.stop)
        b, self.noise, self.i_pA = self.b, 0.05, 5.0
        self.gx.v.update({ZREF: 0.0})
        real_get, n = self.gx.get, [0]

        def get(ref):
            if ref == "dsp-adv-dsp-zpos-mon":
                n[0] += 1
                return Z0 + (self.noise if n[0] % 2 else 0.0)
            return real_get(ref)
        self.gx.get = get
        b._ag_stm_z_reference = lambda t: None
        b._ag_live_state_frozen = lambda: False
        b._ag_current_samples = lambda n=40, dt_s=0: [self.i_pA / 2.6] * n
        b._ag_df_now = lambda: float(np.interp(-(self.gx.v[ZREF] - Z0), 0.1 * np.arange(1, 23), CURVE))
        b._agent_plan = {"kind": "afm_mode", "steps": [], "next": 0, "log": [], "target": (100.0, -50.0)}
        self.windows = []

        def window(c, w, h, v, stage):
            self.windows.append(round(self.gx.v[ZREF] - b._agent_plan["z_dfmin"], 3))
            b.runner.connect().startscan()
            return {"status": "ok"}
        b._ag_step_afm_window = window
        b._ag_afm_result = lambda j, h: dict(res(h, .12 - .2 * h), png="/x/y.png")
        b._ag_guard_start = lambda t, top: setattr(b, "_ag_guard", {"on": True, "lifts": 0, "t_beat": time.time()})

    def enter(self):
        r = self.b._ag_step_afm_mode()
        self.assertNotIn("stop", r)
        r = self.b._ag_step_z_approach()
        self.assertIn("reached", r)
        return r

    def run_job(self, kind, n=40, **k):
        self.assertIsNone(self.b._ag_job_start(kind, **k))
        for _ in range(n):
            self.b._ag_job_tick()
            if not self.b._ag_job["on"]:
                break
            if self.gx.scanning:
                self.gx.scanning = False
                self.gx.write_log("*EndOfScan : OK : ")
        return self.b._ag_job

    def test_noise_gate_changes_nothing(self):
        self.noise = 0.6
        self.assertIn("not quiet", self.b._ag_step_afm_mode()["stop"])
        self.assertEqual(self.gx.calls, [])

    def test_level_is_raised_only_after_the_bias(self):
        self.b._ag_step_afm_mode()
        c = [(r, v) for k, r, v in self.gx.calls if r in (LEVEL, BIAS)]
        self.assertEqual(c, [(LEVEL, .1), (BIAS, -.007), (LEVEL, .3)])

    def test_approach_returns_to_the_minimum(self):
        self.enter()
        self.assertAlmostEqual(self.b._agent_plan["z_dfmin"] - self.b._agent_plan["z_start"], -1.7, delta=.06)
        self.assertAlmostEqual(self.gx.v[ZREF], self.b._agent_plan["z_dfmin"], delta=.01)

    def test_current_peaks_still_stop_first(self):
        self.b._ag_step_afm_mode()
        self.i_pA = 200.0
        self.assertIn("peak", self.b._ag_step_z_approach()["reached"])
        self.assertIsNone(self.b._agent_plan["z_dfmin"])
        self.assertIn("no dF minimum", self.b._ag_job_start("ring_test"))

    def test_ring_test_then_image(self):
        self.enter()
        j = self.run_job("ring_test", keep_afm=True)
        self.assertTrue(j["success"], j["msg"])
        self.assertEqual([round(x, 2) for x in self.windows], [0, -.15, -.3, -.45])
        self.assertEqual(self.b._agent_plan["ring_h"], -.45)
        self.assertEqual(self.gx.v[BIAS], -.007)                              # the image follows: still AFM
        j = self.run_job("afm_image", arg="50")
        self.assertTrue(j["success"], j["msg"])
        self.assertEqual((self.gx.v[BIAS], self.gx.v[LEVEL]), (.1, 0))          # STM at the end
        self.assertAlmostEqual(self.windows[-1], -.45, delta=.01)

    def test_no_rings_goes_back_to_stm(self):
        self.enter()
        self.b._ag_afm_result = lambda j, h: dict(res(h, .12), png="/x/y.png")
        j = self.run_job("ring_test", keep_afm=True)
        self.assertFalse(j["success"])
        self.assertEqual(self.gx.v[BIAS], .1)

    def test_too_close_stops_the_series(self):
        self.enter()
        self.b._ag_afm_result = lambda j, h: dict(res(h, .2, close=.8 if h < -.1 else .1), png="/x/y.png")
        self.run_job("ring_test")
        self.assertEqual(len(self.windows), 2)

    def test_never_deeper_than_the_limit(self):
        self.enter()
        self.assertIn("below the limit", self.b._ag_afm_at(-.5, {"size": 28, "kind": "ring_test"})["stop"])

    def test_takeover_sends_nothing(self):
        self.enter()
        self.b._ag_job_start("ring_test")
        self.b._ag_job_tick()
        n = len(self.gx.calls)
        self.b._ag_latch("operator")
        self.b._ag_job_tick()
        self.assertEqual((len(self.gx.calls), self.b._ag_job["on"], self.gx.scanning), (n, False, True))

    def test_dead_guard_stops_the_scan(self):
        self.enter()
        self.b._ag_job_start("ring_test")
        self.b._ag_job_tick()
        self.b._ag_guard["t_beat"] -= 60
        self.b._ag_job_tick()
        self.assertEqual((self.gx.scanning, self.gx.v[BIAS]), (False, .1))

    def guard(self):
        b = self.b
        g = {"on": True, "lifts": 0, "stopped": None, "t_beat": 0, "peak_pA": 0., "t_start": time.time(),
             "limit_pA": 330., "max_lifts": 4, "z_top": Z0, "gain": 2.6}
        self.gx.v[ZREF] = Z0 - 2.0
        b.runner.connect().startscan()
        b._ag_guard_loop(g)
        return g

    def test_guard_lifts_then_stops(self):
        self.i_pA = 400.0
        g = self.guard()
        self.assertEqual((g["lifts"], self.gx.scanning), (4, False))
        self.assertAlmostEqual(self.gx.v[ZREF], Z0 - 1.6)

    def test_guard_stops_without_current_reading(self):
        self.b._ag_current_samples = lambda n=1, dt_s=0: []
        with mock.patch.object(A, "GUARD_BLIND_S", 0.01):
            self.assertIn("no current", self.guard()["stopped"])

    def test_guard_stops_when_a_lift_fails(self):
        self.i_pA = 400.0
        self.b.run_microscope_operation = lambda *a, **k: {"blocked": True}
        self.assertIn("lift", self.guard()["stopped"])

    def test_guard_hands_off_after_takeover(self):
        self.i_pA = 400.0
        self.b._ag_takeover = {"why": "x"}
        g = self.guard()
        self.assertEqual((g["lifts"], self.gx.scanning), (0, True))

    def test_quiet(self):
        with mock.patch.object(A, "QUIET_ROUNDS", 5):
            self.assertIsNone(self.b._ag_job_start("quiet"))
            for _ in range(3):
                self.b._ag_job["t"] = 0
                self.b._ag_job_tick()
            self.assertTrue(self.b._ag_job["success"])
            self.noise = 0.6
            self.b._ag_job_start("quiet")
            for _ in range(5):
                self.b._ag_job["t"] = 0
                self.b._ag_job_tick()
            self.assertFalse(self.b._ag_job["success"])

    def test_creep_repeats_the_frame(self):
        b, vals = self.b, [60, 30, 8]
        b._ag_step_start = lambda: (b.runner.connect().startscan(), {"status": "ok"})[1]
        b._ag_last_topos = lambda n=2: [__file__, __file__]
        t = [time.time()]
        with mock.patch.object(A, "read_topo", lambda p: {}), \
                mock.patch.object(A, "creep_between", lambda *a: {"pm_h": vals.pop(0)}), \
                mock.patch.object(A.os.path, "getmtime", lambda p: time.time()), \
                mock.patch.object(A.time, "time", lambda: t.__setitem__(0, t[0] + 0.3) or t[0]):
            j = self.run_job("creep", n=400)
        self.assertTrue(j["success"], j["msg"])
        self.assertEqual((j["round"], vals), (2, []))

    def test_whole_sequence(self):
        b = self.b
        b._ag_armed = b._ag_auto = b._ag_watch_on = True
        self.enter()
        b._ag_seq = {"goal": None, "items": ["ringtest", "afmimage"], "args": ["", "40"], "i": 0, "started": False,
                     "blocked": None, "idle_since": None, "t": 0, "t_tick": 0, "n_plans": 0, "item_t": 0}
        for _ in range(40):
            if not b._ag_seq_active():
                break
            b._ag_seq["t_tick"] = 0
            b._ag_live_state()["scanning"] = self.gx.scanning
            b._ag_seq_tick()
            if self.gx.scanning:
                b._ag_seq["t_tick"] = 0
                b._ag_live_state()["scanning"] = True
                b._ag_seq_tick()                                              # ticks must reach the job while it scans
                self.gx.scanning = False
                self.gx.write_log("*EndOfScan : OK : ")
        self.assertFalse(b._ag_seq_active(), b._ag_seq)
        self.assertEqual((len(self.windows), self.gx.v[BIAS]), (5, .1))


if __name__ == "__main__":
    unittest.main()
