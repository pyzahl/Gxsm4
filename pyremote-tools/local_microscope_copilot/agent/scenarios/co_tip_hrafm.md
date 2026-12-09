# Scenario: co_tip_hrafm

Goal: a CO-terminated tip and bond-resolved constant-height AFM over target molecules.

- Precondition: metal tip better than −4 Hz (else switch to tip_tune_metal first).
- CO pickup: follow agent/knowledge/procedures/co_tip.md (general part + the substrate section; Au(111): 10 pA /
  100 mV, ~380 A/s, optionally 70–80 mV, mostly avoid molecules, clean step edges help). Signs of pickup: an abrupt,
  persistent Z + dF step between rows, a sharper image, CO on the surface now appears as dark dips with a bright rim.
- After a CO dose: `wait_thermal` until the head is back near base (about 4.3 K) plus 30–45 min for drift.
- HR-AFM approach: proposals are limited to Z steps of 10–20 pm; stop if the current exceeds 60 pA (0.1 nA limit).
- Allowed actions: rescan_patch, move_tip_to_candidate, wait_thermal, switch_afm, switch_stm, no_action, ask_operator.
