---
title: Hyperjump (coarse relocation to pristine area) -- operator procedure
compact: true
topics: [explore]
---
# Hyperjump

## Key points
- When: the area reachable by offsets (+-2500 A) is used up or too messy, or the playground / target got buried:
  relocate with a coarse move to pristine, never-seen area ("hyperjump", operator's term). Typically 2 coarse steps
  to the right; coarse steps are rough and not reversible precisely. After it: 'New site' (map memory starts fresh).
- Part 1, safe retract (operator, 2026-12-08), executor plan "hyperjump" (each instrument step needs a click):
  a) stop scan;
  b) current level = current setpoint (gxsm4process set_current_level_zcontrol): current-limited constant height;
  c) Z-position reference (dsp-adv-dsp-zpos-ref) := max(+800 A, Z + 1200 A) (GXSM convention, dsp-adv-dsp-zpos-mon);
     it must be inside the Z range (about +-950 A); if not: STOP for now (later, not taught yet: Z reference all up
     and a coarse Z step up first);
  d) verify Z rose before any coarse move.
- What current level = current setpoint does (operator, 2026-12-08): like constant-height AFM mode, but at the Z
  reference (high up) and with the default tunnel current as the maximum allowed current (safety): a too low Z
  reference cannot be forced -- if the current exceeds the level, the feedback lifts Z. Tested 14:58: level 0 -> 0.01
  nA with the reference at the current Z (-436.6 vs -434.2 A): Z unchanged (+-0.1 A), current 3-5 pA.
  Then reference := +800 A (Z -433.8 + 1200 = 766 < 800): Z reached +800.0 A within 2 s, current ~0 pA.
- Part 2, coarse move (operator, 2026-12-08): "do coarse START -2 2 80.0 1000.0" = direction -2 (-Y), 2 steps,
  80 V, 1000 us per step -- ONLY with the tip high up (too fast for the feedback to follow safely). Exactly three
  THV5 HTTP requests: (1) http://192.168.40.10/coarse?v0=80&p0=1000000&a0=1&c0=0
  (2) http://192.168.40.10/coarse?v=80&p0=1000&a0=Y&c0=-2&bs=0, then "do coarse STOP -2":
  (3) http://192.168.40.10/coarse?v=0&p0=0&a0=Y&c0=0&bs=0. Executor step e) (Level 3, click) checks first: current
  level > 0, Z at the retract reference, no tunnel current; it always sends the STOP.
- After the coarse STOP (tip still up): GXSM offset X/Y to 0,0 -- the new site starts centred. Ideally before the
  tip goes down; doing it afterwards in feedback is safe too (done 15:10: Z steady -445 A). (operator, 2026-12-08)
- Keep Z up only the minimal time needed for the jump (Z extension creeps): retract -> coarse -> offset ->
  re-approach without pauses. (operator, 2026-12-08)
- Part 3, re-approach (operator, 2026-12-08): back to normal feedback with set_current_level_0() (current level 0):
  the feedback approaches from the retract reference to the surface at the tunnel setpoint. Test 15:07: +800 A ->
  -455 A in ~6 s, settled at -450 A with 8-9 pA (setpoint 10 pA), Z 2.16 V of +-5 V. If Z runs to the end of its
  range instead, the surface is out of fine reach -- coarse approach needed (procedure pending).
- After the jump: 'New site' (map memory starts fresh), first a map at offset 0,0.
- Level check after a hyperjump / initial start (operator, 2026-12-08): piezo creep (worse the longer Z was up --
  minutes instead of seconds) tilts the scan. Use the fast scan axis (X) for levelling (Scan Leveling tab functions:
  measure over the recent 64 lines, correct dsp-adv-scan-slope-x, verify). Agent rule: in the first scan at a new
  site and ALWAYS before constant-height AFM: fast-X slope <= 0.001 A/A, else correct; if the correction makes it
  worse, restore the previous value and ask the operator. Important for constant-height AFM.
- LN2 refill (operator, 2026-12-11): the operator retracts Z for the fill; afterwards expect creep for about an hour
  (Z re-extension + thermal settling). In that hour: level checks on every new frame, watch the AFM dF background
  drift (tip creeping closer), avoid long constant-height maps or re-check the height often.
- Pre-requisite (operator, 2026-12-08): automatic levelling needs a mostly flat surface. The operator can level on
  steps and with molecules by inspecting the scan lines; the agent uses a robust slope (median of pixel-to-pixel
  differences, steps / molecule edges excluded) and only levels by itself if >= 60 % of each line is on one terrace
  level (+-0.5 A); otherwise it asks the operator to level by hand. Calibration on the 2026-12-08 maps: flat 86 %,
  one big step 69 % (robust 0.0007 vs plain fit 0.0028 A/A), step + ribbons 44-49 %, dense ribbon zoom 35 %.
- Z sign: the RPSPMC monitor-block Z has the opposite sign of GXSM's Z (monitor +394 A while GXSM showed -418 A).
  Use GXSM's dsp-adv-dsp-zpos-mon for any Z decision.
