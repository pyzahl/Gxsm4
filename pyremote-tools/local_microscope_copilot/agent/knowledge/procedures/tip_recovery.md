---
title: Recovering a bad tip (generic decision ladder)
compact: true
topics: [tip]
---
# Tip recovery: decision ladder

How to bring a blunt, double or unstable metal tip back to a sharp single apex, on any soft metal surface. The rules
are generic; the numbers in brackets are examples measured on Au(111), 2026-12-30/31. Limits set elsewhere (goal,
operator, code) always win. Steps 3 and 4 below need the operator's approval.

## Key points
- A good tip passes FOUR tests: base dF about -4 Hz or better on fresh flat metal, sharp edges on all sides, every
  isolated spot appears once, and dF repeats at 2 fresh spots. One good test does not replace the others. (operator +
  measured, 2026-12-31)
- Measure dF only on flat ground (Z spread within 12 A below 0.8 A). On a mound it looks too good. (measured, 2026-12-31)
- Partner at the same offset beside every spot = double tip. Check BEFORE a series of dips. Small dips cannot remove
  it. (operator, 2026-12-31)
- No trend after 5-6 equal dips: go one level up, do not repeat. Order: 4-5 A dips, 6-8 A dips, one 12-20 A dip,
  cleanup pulse -3..-4 V; the last two need the operator's approval. Then touch up again. (operator, 2026-12-31)
- After a big action: find a known object again and correct all stored positions, the apex may have moved by 100 A.
  Keep >= 1500 A from the targets, debris flies far and to all sides. (measured, 2026-12-31)
- CO ring test = height series from the dF minimum inward. Positive dF on the core and a bright dot in the centre of
  features = too close, go back out; it is NOT a bad CO. (operator, 2026-12-31)
- Lines that repeat exactly along the slow axis = end of the scanner travel, not surface. (measured, 2026-12-31)

- The ladder is a guide, not a program: experienced operators branch by feel, from past images and rough statistics.
  Compare with similar past cases, say how sure you are, and offer alternatives. (operator, 2026-12-31)

## Principles
1. **One question per action.** Before acting, write down what you expect to see if it worked. Check that, then decide.
2. **Smallest action first, but watch the trend.** Results scatter from dip to dip. One good value is not a success
   and one bad value is not a failure. No trend after about 5-6 equal actions = this level does not work: go one level
   up, do not repeat. (40 dips of 4-7 A in one night changed nothing: the tip was double.)
3. **Every action needs fresh, flat, empty ground**, far from the targets, and far from earlier imprints.
4. **Never judge the tip on ground you just changed.**

## Four tests: a good tip passes all of them
| Test | How | Good | Bad |
|---|---|---|---|
| Base dF | reference gap, fresh flat metal | about -4 Hz or closer to zero | -5 Hz or worse: blunt |
| Edges | small STM image of a known object | sharp on all sides | soft edges, or soft on one side only |
| Single apex | larger image over 3 or more isolated spots | each spot appears once | each spot has a partner at the SAME offset |
| Repeatability | dF at 2 fresh spots >= 80 A apart | agree within ~0.3 Hz | different values: apex still changing |

- **A good value in one test does not replace the others.** (A CO signature of 11-16 pm looked excellent while the
  object's edges were blurry and dF was about -6 Hz: the operator rejected that tip, rightly.)
- **Flatness before dF:** measure Z at the spot and 12 A to each side. Spread above 0.8 A = not flat, value invalid.
  Standing on a mound makes dF look too good. (-3.1 Hz on an old mound, -8.8 Hz beside it; -1.6 Hz on a lump, -5.3 Hz
  beside it.)

## Double tip: look for it early
- Image an area that holds several isolated spots or earlier imprints, wide enough to show a partner 100 A away.
- Same offset and direction at every spot = second apex. Only at one spot = loose material.
- **Small shoulder:** a bump at the same side of every imprint, only 5-10 A from the main point, is a minor second
  point on ONE apex. One dip a bit deeper than the last ones (9 A after 5 A) can round it off: -5.7 -> -3.3 Hz, all
  imprints round again. Then stop dipping. (operator's choice, 2026-12-31)
- **Compare in one picture:** image the same frame before and after a dip. Old imprints are the test objects for the
  new apex: if ALL of them become round, the tip changed, not the surface.
- Two kinds: a faint **copy** (second apex images, does not touch) and a second **imprint** (second apex touches).
- Do this check **before** a series of dips, and again after about 5 dips. Small dips press both apexes in and cannot
  remove a double tip.
- Keep dips >= 100 A apart when you want to read the imprints. If they overlap, do not guess: go to new ground, make
  one dip and image it alone.

## The ladder
Go up one level only when the present level shows no trend. After levels 3 and 4 always return to level 1.

1. **Touch-up:** dip of 4-5 A at 0 V. Up to about 5. For a single apex that is only slightly blunt.
2. **Fine tune:** dip of 6-8 A at 0 V, slow down (~30 s), fast back. Up to about 5.
3. **Single deeper dip** of 12-20 A (operator approval). Once, on open ground. For a double or very blunt tip.
   (15 A: -7.0 -> -4.2 Hz, copies and second imprints gone, mound 12 A high and rugged.)
4. **Cleanup pulse** of -3 to -4 V while 1-1.7 A closer, ~50 ms (operator approval). Increase step by step, one pulse
   per spot, and stop at the first clear change. For a tip that carries a big lump. (-3.0 and -3.5 V: no change;
   -4.0 V: a 40 A high lump dropped, -8.8 -> -5.3 Hz.)
5. **Still bad after several rounds:** repeat the whole ladder on new ground, then ask the operator.

A rugged imprint after level 3 is normal: the apex is new, but still needs level 1.

## Beyond the ladder: judgement
The operator: the real process has many more, "intuitive" branches that are hard to put into numbers, but they rest
on statistics and on images seen before. So treat the ladder as the default when nothing better is known, and build
the intuition from cases:

- **Look at the whole picture, not one number:** shape of the edges, symmetry, noise, stability during the scan, look
  of the last imprint, how the tip got into this state, what was already tried, how much clean ground is left.
- **Recall before acting:** find the 3-5 most similar past cases (same kind of image, similar dF, same history) and
  ask what was done and what came out. Prefer cases with pictures. If they disagree, say so.
- **Think in chances, not certainties:** the same action gives different results. Compare how often it helped in
  similar cases, and what it costs when it fails (ground, time, a usable tip).
- **Skipping or repeating a level is allowed** when the picture gives a reason. Write the reason down.
- **A usable tip has value:** set the stop limit generously (-3.8 Hz, not -3.5) and take an image at the first usable
  value, before any further dip. (A series ran on past -3.5 Hz because of a strict limit and ended at -5.9 Hz.)
- **Unsure between two branches:** show the operator both, with the image, and ask which one and what gave it away.
  That short answer is the most valuable training data there is.

One case record per decision, so that experience adds up:
`state (image, dF, edges, single/double, history) | options considered | choice and reason | who decided |
expected | result (image, dF on fresh ground) | what I would do next time`

Do not turn a single case into a rule. A pattern becomes a rule only after several cases, or when the operator says so.

## After a big action (levels 3 and 4)
- **Debris:** a cleanup pulse can scatter tall lumps far and to ALL sides (measured: at least 480 A from the pulse;
  700 A from a target was only just enough). Stay >= 1500 A away from targets and test objects if the travel allows,
  image all sides before saying where the debris is, and check the target in STM before going on.
- **Positions shift:** the new apex can sit elsewhere on the tip, so all stored positions are off by one common
  vector. (18 A right, 98 A down.) Find one known object again, compute the shift, correct ALL stored positions, and
  confirm the target in STM before measuring there.
- **Verify that the action happened:** short pulses are invisible in slow monitors. Read the recorded trace.

- **Loose piece on the tip (suspected):** pulses that normally work do nothing, then a stronger one (here 5 V after 4 V
  without effect) drops a very large load at once. After that the apex is a new, unknown one: light touch-ups are not
  enough, follow with a MAJOR tune (deeper dips than the normal limits), then finish with light ones. Pulses and dips
  beyond the normal limits only by the operator or with the operator's explicit OK. (operator, 2026-12-31; outcome open)

## Then the CO
<!-- topics: co, tip -->
1. All four tests passed -> pickup scans over ground with several CO.
   No pickup after 1-2 passes with a good apex: move to FRESH ground with other CO, do not repeat the same ones and do
   not dip. (Both own pickups came on the first pass over new ground; ~60 repeated passes gave none.)
2. dF or contrast step in the scan, and a sombrero (bright centre, dark even ring) on the CO after it = pickup.
3. Compare all four edge directions (top, bottom, left, right) before and after the pickup. One side turning soft right
   after the pickup = CO off-centre or leaning: do not start a ring test with it. (operator, 2026-12-31; case: only the
   bottom edges went from about 7 to 11 A wide, and the ring test then showed only noise over the ribbon.)
   Check the object's edges again with the CO. Soft edges: give this CO up and go back to level 1.
4. Final proof is only a constant-height AFM test on a known object: sharp and symmetric rings. Sombrero and sharp
   edges in STM are necessary, NOT sufficient. (2026-12-31: round sombrero 9-12 pm, sharp edges, dF minimum -8.6 Hz
   with a clear turn, but no rings at 0.5-0.8 A below the minimum and a jumpy current = CO loose or tilted.)
   Always run this short test before any long image, as a HEIGHT SERIES: start at the dF minimum over the molecule and
   step in by 0.1-0.2 A, one small frame per height. No verdict on a CO from close heights alone.
   Too close looks like this: dF over the carbon core turns positive, the core is flat and bright, the current gets
   spikes, and a bright repulsive dot sits in the centre of the features or rings (most visible at small amplitude).
   That is EXPECTED for a sensitive, well placed CO (or another small fragment), not a sign of a bad tip: go back out.
   Too close for a normal image, but a relevant range for force maps. (operator, 2026-12-31; case: an upright CO was
   tested only 0.6-1.0 A below the minimum and given up too early.)
5. Good metal apex, bad CO: keep the apex, change only the CO (gentle -2 V pulse, or a new pickup pass).
6. No pickup in ~5 passes over fresh ground with an excellent apex: ONE 5 A touch-up, check two fresh spots, hunt
   again. (Pickup came in the very next pass.)

## Working rules
- **Scanner limits:** if consecutive lines repeat exactly along the slow axis, the scanner is at its end. That part of
  the image is not real. Note the limit and stay clear of it.
- **Keep a map of used ground:** imprints, debris, targets, edges of travel.
- **Operator remarks come first.** If the operator sees something in a running image, stop, check that, and note the
  rule behind it.
- **Log each action:** position, parameters, dF before and after on fresh ground, Z change, picture, conclusion.
- **Unstable day: give it a break.** If plain STM shows streaks or drifting contrast, do not dip or pulse. Let the same
  STM frame (about 400 x 400 A) repeat in a loop: it helps the system settle and records the long-term stability.
  Some days nothing works and then it is suddenly perfect, without a known reason. (operator, 2026-12-31)
- Pause a series only between actions, never in the middle of a dip.

Related: tip_diagnostics.md (single measures, ledgers), procedures/co_tip.md (CO pickup settings, AFM facts).
