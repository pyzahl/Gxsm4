---
title: Operator practice and strategy
compact: true
---
# Operator practice and strategy

## Key points
- A session is a strategy game: explore the unknown (map, fog of war), avoid traps (tall clusters, debris), find the
  gold (CO, the target structure), keep health up (tip tuning), take only calculated risks toward the goal.
- Thresholds (dF classes, current limits) are inputs to judgement, not the decision. Context matters: sample
  crowding, where clean areas are, tip history, temperature and drift. (operator, 2026-12-03)
- Tip conditioning is stochastic and only indirectly controlled: least necessary, gentlest action first; escalate
  only after several gentle attempts fail; re-measure after every action. (operator, 2026-11-18)
- The clean "playground" used for tip tuning is a resource: deep dips leave mounds and debris. Tune on clean Au,
  away from molecules and CO; find that spot with an overview first. (operator, 2026-12-03)
- Minor tip degradation during a long hunt is unavoidable: plan frequent small tip tunes to keep the tip sharp; get
  CO and try to keep it; when the tip looks CO-like, go for AFM on any relevant candidate at once. (operator, 2026-12-08)
- Spend scan time where the features are: overview -> detect features -> patch/zoom (SLS sub-windows over the
  molecules), not blind repeats or mosaics. (operator, 2026-12-03)

## Mode-switch macros (operator hotkeys, PyRemote action scripts)
- Shift-F4 (sf4.py), STM -> constant-height AFM: average Z over about 1 s, set it as the Z-pos reference,
  fast-return 3, current-level limit 0.1 nA (protection), bias 1 mV, scan speed 20 A/s. Tip must be on top of a
  molecule when switching.
- Shift-F3 (sf3.py), back to STM: Z ref = measured Z + 2 A, fast-return 1, setpoint 10 pA, bias 0.1 V,
  current-level 0, speed 350 A/s.
- Treat both as building blocks with context-dependent parameters, not fixed recipes.

## HR-AFM approach (operator, 2026-12-03)
1. Shift-F4 over a molecule (constant height, 1 mV).
2. Scan over the molecule and step Z down slowly (10-20 pm) until the dF contrast looks right.
3. The small tunnel current at 1 mV is the proximity gauge: good tip -> repulsive (bond) contrast at about
   10-30 pA; blunt tip may need 100 pA or more (the 0.1 nA protection limit sits right there).
4. Contrast but blurry -> slow second pass (about 15 A/s). Only dark/black -> go closer in small steps.

## CO
- CO pickup often happens by itself: good tip, clean surface, less-coordinated CO after a fresh dose, scanning at
  10 pA / 100 mV; lowering the bias to 70-80 mV can help. (operator, 2026-12-04)
- CO-tip indicator: CO molecules on Au(111) appear as tiny spots WITH A HALO (ring) only with a CO-terminated tip;
  with a metal tip CO is just a very faint small dark spot. (operator-annotated, 2026-11-18)

## Navigation
- Coarse moves are NOT recorded in any log. After a coarse move the operator usually restarts at offset 0/0, so
  positions of different coarse sites overlap numerically: the operator marks a new site.
- Fine-offset reach is about +-2500 A around the coarse position; the whole frame must fit.
- After big tip actions the operator often moves far away blindly to avoid re-contamination, so before/after images
  are often of different places.
