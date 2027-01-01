---
title: Operator practice and strategy
compact: true
topics: [explore]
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
<!-- topics: explore, afm -->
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
<!-- topics: afm -->
- Shift-F4 (sf4.py), STM -> constant-height AFM: average Z over about 1 s, set it as the Z-pos reference,
  fast-return 3, current-level limit 0.1 nA (protection), bias 1 mV, scan speed 20 A/s. Tip must be on top of a
  molecule when switching.
- Shift-F3 (sf3.py), back to STM: Z ref = measured Z + 2 A, fast-return 1, setpoint 10 pA, bias 0.1 V,
  current-level 0, speed 350 A/s.
- Treat both as building blocks with context-dependent parameters, not fixed recipes.
- AFM-mode safety (operator, 2026-12-14): in constant height (current level > 0 or bias ~1 mV) go back to STM
  (Shift-F3 safe retract) before ANY larger change: frame move, range change, full-frame STM scan, tip move to another
  place, dip, coarse move. The agent does this by itself before such a step (logged as `afm_to_stm`). Inside AFM only
  SLS windows in the same frame and small moves (<= 30 A) stay in AFM.
- On the operator's request the agent keeps the CURRENT AFM mode and stays at the frame ("AFM here" button / steer
  `afm here`): the operator's bias, current level, Z ref and pixel are kept (no new Shift-F4). It rescans the
  operator's SLS window and images features inside the frame in SLS windows at the same Z (`afm x y [len]` /
  `#n afm` add one); Z is tuned with the follow-ups (closer / slow / level). Afterwards it waits there.
- Observed 2026-12-14 (scan 818): operator AFM in a 165 A frame at 1000 px (0.165 A/px), 1 mV, current level
  0.5 nA, 20 A/s, SLS window ~64 x 37 A -- the operator also works with a higher current level than the 0.1 nA start.
- Operator zoom choice (2026-12-14, scans 839 -> next): a 165 A AFM overview (dF channel) at 0.165 A/px showed a
  fused structure plus a neighbour cut at the window edge. The operator zoomed on the JUNCTION ("gap region") of
  the fused unit: one window ~52 x 50 A that holds the whole unit incl. both pores and the contact region, with a
  few A margin, and leaves the neighbour out. It was done as an SLS window inside the same frame (xs 56, xn 318,
  ys 221, yn 303 px) -- no offset or range change, so it stays in AFM at the same pixel size and Z.
  Lesson: in AFM, zoom by SLS window in the same frame (not a new frame); frame the region of interest (the
  contact / gap between units) whole, square-ish, ~50 A, rather than a tight box on one feature.
  The agent applies this from STM on its own (AFM plan on a MERGED / touching pair candidate): STM overview frame
  >= 160 A around the contact, AFM pixel in that frame, Shift-F4 + Z approach with the tip on the contact (on the
  molecule for a merged pair), Z-adjust window, then test + final SLS window ~54 x 54 A centred on the contact.
  Not for 'separate' pairs: their gap point is bare substrate, a Shift-F4 Z ref there would be too low.

## HR-AFM approach (operator, 2026-12-03)
<!-- topics: afm -->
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
8. Z approach stop rule (operator, 2026-12-14): stop Z down when a FEW PEAK current readings exceed ~70 pA (not the
   median). The RPSPMC current monitor in shared memory reads low by ~2-3x (30 pA shown while GXSM showed ~80 pA;
   2-5 pA at a 10 pA STM setpoint): the agent calibrates it at the AFM-mode step (STM feedback on, real current =
   setpoint). 12-14 example: Shift-F4 Z ref -296.63 A (= ribbon top in STM), current rose from ~110 pm down, the
   intended stop (50-60 pA real) at ~165 pm, the 0.1 nA level limiter held Z from ~180 pm. A Z ref far below that
   point (approach repeated: -6 A) is only held by the limiter -- never continue lowering on a flat current.

## HR-AFM: patches, SLS windows, tip paths (operator, 2026-12-09 to 12-17)
<!-- topics: afm -->
6. Patching around strongly interacting parts (advanced, operator, 2026-12-09, scan 584): a non-planar (3D,
   not cyclized) part of a molecule sticks up and interacts strongly with the CO -- in dF it shows as streaky,
   smeared rows and black/white blobs, the current level gets hit, and the CO is at risk. The flat, cyclized part
   next to it gives clean ring (honeycomb) contrast at the same height. So the operator images the molecule in
   several small SLS patches placed AROUND the 3D part (patchwork), each at a height that suits its area, instead
   of one frame over everything. For planning: keep AFM frames off a protruding part, or scan it farther away
   (higher Z) in its own patch; streaky rows in one patch = move the patch or retract, not "bad tip".
8a. SLS frame budget and tip paths (operator, 2026-12-17):
   - SLS is fine in many cases, but mind the full stored image size in pixels. GXSM has no limit, but avoid a lot
     of unused area around the SLS window: e.g. a 256 A frame at 0.125 A/px = 2048 x 2048 px stored per channel
     for a ~80 A window. Size the frame (or the pixel count) so the window fills a fair part of it.
   - The agent knows every frame and pixel to sub-pixel precision (history), so it can often skip SLS entirely
     and image a plain small frame at the target. Stitching or registering it later is no problem for the agent.
     SLS is mainly "human friendly": one picture with context, and patching AROUND areas to be avoided
     (protruding / strongly interacting parts, see 6.) into ONE image instead of stitching.
   - Tip path: starting a scan or SLS window sends the tip in a DIRECT LINE to the scan start, and in constant
     height it can hit areas to be avoided on the way. Navigate the tip to near the scan start first, step by
     step over safe linear segments (point to point, around tall molecules / clusters / hazards), then start.

## HR-AFM: worked example and tuning from the image (operator, 2026-12-12 to 12-14)
<!-- topics: afm -->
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
9. Further Z tuning from the AFM image itself (operator's 2022 auto-AFM script, ~/BNLBox2T/auto-afm-AI___life.py):
   - Z ref from STM over the molecule: averaged Z on a 3 x 3 grid (2 A spacing) around the centre at 20 mV / 50 pA,
     then constant height with current level ~70 pA (setpoint 0.99 x level) and a very slow servo (CI 3, CP 0);
     exit: CI 35, CP 40, level 0, 250 A/s.
   - Z series per image: start at that Z, step 0.3 A down per image, at most Z_down 1.9 A in total.
   - Image judgement in 3 classes (a Mask R-CNN on the dF image then): 'far' (no / weak ring contrast) -> Z down;
     'close' (distorted, sharp-edged, too strong) -> Z up; 'okay' (clear rings) -> done. On a reversal the step is
     halved; done when the step is < 0.1 A.
   - Judged every ~25 lines while scanning, not only at the end.
   - Scan speed from the dF span of the last line: > 1.0 Hz -> 8 A/s (fast-return 5), > 0.8 -> 10, > 0.5 -> 15,
     > 0.4 -> 20 (fast-return 2), > 0.3 -> 30, else 50 A/s (fast-return 1).
   - Frames then: STM 100 A at 160 px, AFM 45 A at 330 px (0.136 A/px).
   In the agent since 2026-12-14: `afm_quality/` (the pico-pilot labels, new CPU model) judges the live dF image
   (every 25 lines, shown in the AFM live view, ledger 'afm_quality'). 'Auto Z by image' (Execute, Level 2 + Arm)
   applies the rule as the operator does it by hand: watch only the lines since the last Z change -- just enough to
   judge (~70 lines at 0.125 A/px = one 8.7 A patch) -- then step Z and repeat. Limits 1.9 A down, approach floor.
   First live test 12-14, scan 844 (Shift-F4 + approach to ~60 pA): judged FAR (far 65-68 %, good 0 %), as the
   operator saw it ("nice and dark, ring hints").

## STS (bias spectroscopy) (operator, 2026-12-30)
<!-- topics: afm -->
- Before an STS run, set the bias by hand to the STS START voltage (feedback on) and let Z settle, then execute. Not
  required, but recommended: safest and most stable, no guess work about the start height, and faster, because the
  initial ramp has nothing left to do. Set the scan bias back afterwards.
- Bias path: single = initial -> start -> end -> final; Dual Mode = initial -> start -> end -> start -> final.
  initial = final = the bias set at Execute. Sweep at "Slope", initial/final ramps at "Slope Ramp".
- Feedback in the initial/final ramp: "FB off" checked = Z held, unchecked = Z follows. Feedback in the sweep is held
  unless "Feedback On" is checked. (Signal Ranger: "Feedback On" sets both.)
- "Full Ramp" = also record the initial/final ramps. RPSPMC currently always records everything: cut the ramp points
  at both ends before evaluating a spectrum.
- Hazards (from the code and general STM physics, not an operator statement): with "FB off", a ramp from a small scan
  bias to a large start voltage keeps the tip close, so the current can get very high; with feedback on, a ramp through
  0 V moves the tip closer for a moment. Setting the start voltage first avoids both inside the program; when changing
  the bias sign by hand, do not stop near 0 V. Do not use exactly 0 V as start or end.

## GVP position and leftover offsets (operator, 2026-12-30; RPSPMC)
<!-- topics: tip, afm -->
- The GVP position (U, X, Y, Z, A, B, AM, FM) is normally all 0 before and after a program. It is always added: U to the
  set bias, Z to the Z servo output; X, Y are the scan position (0,0 = scan center, before rotation and offset).
- After an abort, a non-zero sum or a conditional stop the offset STAYS (on purpose: no unexpected jump), and the next
  GVP continues from there. X, Y do not matter: a scan start or a tip move sets them. U and Z do matter.
- Signs: Bias entry and GVP U reading, or Z-Pos and GVP Z reading, blink red while NO program runs (> 1 mV, > 0.02 A).
  The GVP U reading includes the set bias; its GVP part is reading minus set bias.
- Removal: a GVP with one row, VSet on, dU = present set bias (NOT 0), dZ = 0, 2 points, time long enough for the Z
  offset, feedback on. Check that dU and dZ show the red "Set" first (row 00 only; in the entry
  type s<value> = set, x = leave unchanged, grey). It needs the operator's OK like any GVP.
- Check for an offset after every aborted dip/GVP, before the next scan or tip action.

## CO
<!-- topics: co -->
- CO pickup often happens by itself: good tip, clean surface, less-coordinated CO after a fresh dose, scanning at
  10 pA / 100 mV; lowering the bias to 70-80 mV can help. (operator, 2026-12-04)
- CO-tip indicator: CO molecules on Au(111) appear as tiny spots WITH A HALO (ring) only with a CO-terminated tip;
  with a metal tip CO is just a very faint small dark spot. (operator-annotated, 2026-11-18)

## Navigation
- Coarse moves (Createc HV5, external HVC tool) are logged since 2026-12-13 10:02: each START/STOP writes
  `RemoteLogEv : CoarseMove START axis=Y- steps=33 volts=.. period=.. sum X=.. Y=.. Z=..` to the gxsm event log
  (Ev_<Mon><YYYY>.log), the AutoSave folder's gxsm-session-events.log and ~/gxsm-coarse-moves.log. `sum` is an
  integrated step count per controller axis (rough position reference, full burst counted, persistent, manual reset
  logged as `CoarseMove RESET`). Before that date coarse moves are NOT in any log.
- After a coarse move the operator usually restarts at offset 0/0, so positions of different coarse sites overlap
  numerically: a CoarseMove line (or, for older data, the operator's mark) starts a new site.
- The agent does this itself: an XY coarse jump in the log (all CoarseMove STARTs between two scan starts = one jump)
  after the current site start -> new site from the time of the first burst (map memory cleared, plan restarts with
  mapping). Z-only jumps (approach, retract) keep the site. The copilot's own coarse requests are logged too
  (src=copilot-hyperjump per burst, src=copilot-approach as one SUMMARY line per auto approach) and added to the
  same step sum.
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

## Tip killers: tall clusters at ribbon junctions (operator example, 2026-12-14)
<!-- topics: explore, tip -->
Tall compact clusters (5-6 A, 50-90 A wide; ribbons often radiate from them like a star, i.e. nucleation
sites) are tip killers. The tip changes when it passes over one: in a topography survey (2.25 A/px, 900 A)
the row median steps by about -1.2 A within 3 rows right at the cluster's row, and below it the ribbons are
blurrier (lateral pixel gradient drops about 15-20 %). A CO tip will almost always be lost there.
- Treat every cluster > 3.5 A as a hazard; after a tip change at its row, label it a confirmed tip killer.
- Never frame a CO / AFM / zoom scan across it. Keep >= 30 A clearance. Prefer frames that end before it,
  or scan the other way.
- After crossing one, assume the tip changed: re-check (STM sharpness, or dF on clean terrace in AFM) before
  trusting registry or AFM quality verdicts from the following rows.
- In a survey of unknown ground this cannot be prevented, and the hazard may not be seen in time (operator,
  2026-12-14). Accept it and record it: the signature is the Z step at the cluster row plus less sharp STM after it.

## Cryostat: LHe level and refill cycle (operator, 2026-12-15)
<!-- topics: co, afm -->
- The LHe level is logged as "LHe Fill Height" in metres, in the same InfluxDB as the head temperature.
- Full is about 0.52-0.55 m, roughly 10 L (about 21 L per metre on average). Boil-off is about 0.03 m per day
  when very full and 0.035-0.05 m per day lower down. Full to 0.1 m takes about 12 days in winter and 9-10 days
  in summer.
- Refill with the reliquefier: about 3 h pre-cool, then about 10 L in 24 h. Start the pre-cool at about 0.02 m
  (about 10 h before the sensor reads 0 m). Watch the He bath sensor ("4Wire Sensor 2 Temperature", cryostat
  bottom), not the head sensor: the bath stays at about 4.04 K down to a 0.00 m reading and warms within about
  1 h below it (4.6 K after 1 h, 5.1 K after 7 h, 7.3 K after 20 h, all seen in 2026).
- During and after a refill the head temperature shifts by a few 10 mK (4.36 -> 4.33 K). Expect slight thermal
  drift in the first scans: prefer a re-check frame before long or zoomed scans.

## SLS needs a freshly scanned frame (operator, 2026-12-16)
<!-- topics: afm, explore -->
With an older scan *loaded from file* as the template, the SLS entries (Xs/Xn/Ys/Yn) were set correctly but
ignored: the scan program written to the hardware was full frame (ProbeVector pc01 n = Nx, REP rep = Ny).
With a newly scanned image in the channel, the same SLS settings worked. Before an SLS scan, make sure the
reference frame was scanned in this session (not loaded); verify via the ProbeVector lines (n / rep = Xn / Yn).

## GXSM crash on icon theme reload (2026-12-16)
<!-- topics: none -->
GXSM4 can crash (SIGSEGV) when the desktop icon theme reloads, for example after a package install that writes to /usr/share/icons, a theme change, or possibly a remote-desktop login. A running scan is then lost; only the last partial AutoSave survives. If GXSM disappears suddenly, check for such an event before suspecting the hardware. Avoid software installs while a scan runs.
