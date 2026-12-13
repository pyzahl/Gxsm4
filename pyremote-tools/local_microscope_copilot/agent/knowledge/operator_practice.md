---
title: Operator practice and strategy
compact: true
---
# Operator practice and strategy

## Key points
- Way of working (the operator's analogy, not a rule set): explore the unknown sample (map it), avoid hazards (tall
  clusters, debris), find what is rare (CO, the target structure), keep the tip in shape (tuning), take only
  calculated risks toward the goal.
- Thresholds (dF classes, current limits) are inputs to judgement, not the decision. Context matters: sample
  crowding, where clean areas are, tip history, temperature and drift. (operator, 2026-12-03)
- Tip conditioning is stochastic and only indirectly controlled: least necessary, gentlest action first; escalate
  only after several gentle attempts fail; re-measure after every action. (operator, 2026-11-18)
- The clean "playground" used for tip tuning is a resource: deep dips leave mounds and debris. Tune on clean Au,
  away from molecules and CO; find that spot with an overview first. (operator, 2026-12-03)
- Minor tip degradation during a long hunt is unavoidable: plan frequent small tip tunes to keep the tip sharp; get
  CO and try to keep it; when the tip looks CO-like, go for AFM on any relevant candidate at once. (operator, 2026-12-08)
- Keep tip-tune actions (dips, pulses) far from objects of potential interest -- at least 300 A from goal
  candidates -- so tip-tune debris never buries them. (operator, 2026-12-08)
- Repeated small, fine zooms over an object of interest can themselves damage it: on 2026-12-08 a blob (up to 4 A) appeared
  on a candidate during its second 0.5 A/px zoom, together with a tip change (base dF -2.1 -> -4.4 Hz). Prefer one
  good zoom, then move on; for AFM choose a spot clear of such blobs (operator: "stay clear of the blob, look at the
  top touching parts"). (measured + operator, 2026-12-08)
- Tip transfers (picking up / dropping material) can also come from external disturbances (vibration, building
  events) and can never be ruled out; frequent rescans are the only way to catch them. So: rescan regularly, and when
  the base dF jumps between scans, check the tip on clean terrace far away before scanning an object of interest
  again. (operator, 2026-12-08)
- Spend scan time where the features are: overview -> detect features -> patch/zoom (SLS sub-windows over the
  molecules), not blind repeats or mosaics. (operator, 2026-12-03)

## Scan geometry and speed (operator, 2026-12-08; code: spm_scan_policy.py)
- STM frames up to 4000 x 4000 A are possible (take long); points as required (range / pixel); coarser pixels for big
  maps. STM pixel down to about 0.7 A is reasonable, finer is hardly useful -- that needs AFM.
- Before every agent scan: Auto Save must be ON (else the scan is not saved) and Scan Repeat OFF (else the scan
  never finishes and the plan never continues). Humans may (un)tick them; GXSM remote actions
  [UN|GET]CHECK-MainAutoSave and [UN|GET]CHECK-SCAN-REPEAT (GETCHECK returns 'TRUE'/'FALSE'). Also SLS (sub line
  scan) must be off: untick it, or set all SLS values SPMC-sls-xs/xn/ys/yn to 0 (same effect). (operator, 2026-12-08)
- AFM (constant height): ~0.15 A/px for a quick view, 0.12-0.10 A/px for nice images.
- Speed by purpose: quick check / overview 2-3 lines/s; a good-quality scan ~1 line/s (slower for small scans
  that matter); large scans up to ~700 A/s. (operator, 2026-12-08) AFM: quick start ~20 A/s, very
  nice 15 A/s or less.

- AFM target choice (operator, 2026-12-08): small bright specks on molecules / at edges are often non-planar (3D)
  defects -- risky for constant-height AFM. Prefer homogeneous (evenly grey) regions; there, places where edges of
  neighbouring molecules meet are the interesting ones.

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
   Z check (operator, 2026-12-12): Shift-F4 must run with the tip OVER the molecule, so its start Z = the STM
   Topo-Z over the molecule at 100 mV / 10 pA (compare with the STM image). In the first AFM SLS window the Topo-Z
   channel shows the actual constant height. It usually ends up MORE than 1 A below the Shift-F4 start: only there
   does the (noisy) current rise to 50-100 pA; above it there is hardly any contrast or an inverted AFM contrast.
   The agent checks both (stop if the start Z is at the substrate level; 'Z-HIGH' hint if the window is < 0.7 A
   below the start with weak contrast).
3. The small tunnel current at 1 mV is the proximity gauge: good tip -> repulsive (bond) contrast at about
   10-30 pA; blunt tip may need 100 pA or more (the 0.1 nA protection limit sits right there).
4. Contrast but blurry -> slow second pass. Only dark/black -> go closer in small steps.
   Scan speed (operator, 2026-12-11): 15 A/s is normally fine (agent AFM default); 20 A/s = fast; down to 8 A/s
   (very slow) helps in noisy conditions.
   Current level ("Fuzzy Level", the safety lift; default 0.1 nA): may be raised up to 0.25 nA at 1 mV when needed
   -- poor contrast and Z already starts responding (lifting) as 100 pA is reached. Never above 0.25 nA; only in
   constant height at ~1 mV. (operator, 2026-12-11)
   Start with 0.1 nA and raise it only as required (operator, 2026-12-12) -- the agent's AFM mode does the same.
5. Watch in constant height (default channels CH0 Z/Topo, CH1 Current, CH2 dFrequency; operator, 2026-12-09):
   Z is the constant set height, EXCEPT where the current level (0.1 nA) is exceeded -- then Z goes above the set
   height to avoid a crash. Z lifts = the tip is at the limit there (streaky dF lines over that molecule). dF is the
   image; its background drifting more negative = tip creeping closer, so the current over molecules rises.
   Often done in SLS mode (sub-window inside an STM frame, for context around it).
6. Patching around strongly interacting parts (advanced, operator, 2026-12-09, scan 584): a non-planar (3D,
   not cyclized) part of a molecule sticks up and interacts strongly with the CO -- in dF it shows as streaky,
   smeared rows and black/white blobs, the current level gets hit, and the CO is at risk. The flat, cyclized part
   next to it gives clean ring (honeycomb) contrast at the same height. So the operator images the molecule in
   several small SLS patches placed AROUND the 3D part (patchwork), each at a height that suits its area, instead
   of one frame over everything. For planning: keep AFM frames off a protruding part, or scan it farther away
   (higher Z) in its own patch; streaky rows in one patch = move the patch or retract, not "bad tip".
7. Worked example, CO tip -> best HR-AFM image (operator, 2026-12-12, reconstructed from the scan headers):
   - CO tip seen in the agent's last STM zoom frame (200 A, 1 A/px, 100 mV / 10 pA). The operator did NOT move:
     same frame, same offset, no new survey -- a CO tip is short-lived, use it where it is.
   - Same 200 A frame set to 1600 px (0.125 A/px); the AFM runs as an SLS sub-window inside it, so the STM
     context around it stays in one picture.
   - Shift-F4 over a molecule: constant height, 1 mV. Final Z ref about 1.0 A below the STM (100 mV/10 pA) Z
     over the molecule (-293.6 -> -294.6 A), about 0.3 A above the STM Z over bare Au (-294.9 A).
   - WHY SLS (operator): the Z adjustment is done by scanning (very slowly) ONLY over the molecule with a small
     SLS window -- a full frame at AFM speed would take forever per Z step. Three stages:
     1. Z adjust: small SLS window just over the molecule(s), step Z until the contrast is right (scan 731,
        ~86 x 76 A, 20 A/s).
     2. A little bigger test window at that height (732, ~114 A, 20 A/s, stopped once it looked right).
     3. Final image: frame the WHOLE object with a decent border around it, slow (733, ~114 x 115 A, 15 A/s,
        ~2.5 h) -- the best image. The height found in stage 1 was kept for stages 2 and 3.
   - Afterwards Shift-F3 back to STM (Z ref + 2 A, 100 mV / 10 pA, 350 A/s) and a 0.5 A/px STM check of the same
     200 A frame.
   - The CO survived more than 4 h of constant height. Plan rule: small SLS over the molecule for Z, then a
     slightly bigger test, then the final frame sized to the whole object (here ~110 A) plus a border.
   - The operator sets each SLS window visually with a rectangle object; the agent's AFM plan computes the same
     windows from the target position/size (SPMC-sls-xs/xn/ys/yn, pixels of the current frame) and stays in the
     STM frame. Advantages of SLS over a new zoom frame: the STM context stays, the whole object or other parts can
     be selected next, and critical areas can be patched around into ONE image (several windows, see 6.).
     Patch planning by the agent: not yet (operator does it).

## CO
- CO pickup often happens by itself: good tip, clean surface, less-coordinated CO after a fresh dose, scanning at
  10 pA / 100 mV; lowering the bias to 70-80 mV can help. (operator, 2026-12-04)
- CO-tip indicator: CO molecules on Au(111) appear as tiny spots WITH A HALO (ring) only with a CO-terminated tip;
  with a metal tip CO is just a very faint small dark spot. (operator-annotated, 2026-11-18)

## Navigation
- Coarse moves are NOT recorded in any log. After a coarse move the operator usually restarts at offset 0/0, so
  positions of different coarse sites overlap numerically: the operator marks a new site.
- Fine-offset reach is about +-2500 A around the coarse position; the whole frame must fit.
- New map frame after a target is lost or the area got messy: stop the scan, move the offset well away from that area
  (frame edge >= 300 A from damaged spots), map e.g. 900 x 900 A at 400 x 400 px, taking the older scans of this
  location into account. (operator, 2026-12-08)
- "Hyperjump" (operator's term): when the area reachable by offsets is used up or too messy, a coarse move relocates
  to pristine, never-seen area -- typically "2 coarse steps to the right". Coarse steps are rough: 2 steps back
  return only roughly, maybe or maybe not, to the old place, but certainly far off the current range. The exact
  procedure will come from the operator (pending). After a jump, mark a new site. (operator, 2026-12-08)
- After big tip actions the operator often moves far away blindly to avoid re-contamination, so before/after images
  are often of different places.
