---
title: Getting and keeping a CO tip (procedure, by substrate)
compact: true
---
# CO tip procedure

How to get a CO-terminated tip for bond-resolved (HR) constant-height AFM, and how to keep it. The general part
applies everywhere; the strategy depends on the substrate (crystal) and on the molecules around. A goal names its
substrate in goal.md (`substrate: Au111`); the agent then uses the matching section below.

## What the agent does (plan step "get a CO tip")
The agent follows this file: it scans for a CO pickup on clean ground (>= 300 A from the candidates, same site rules
as a tip tune) with the settings of the `co_pick` block -- the block in the goal's substrate section wins over the
general one below. After each pickup scan it scans again, until the operator types **co on** (Steer the agent) or
ticks "CO tip on now"; after `scans_before_asking` scans it stops and asks. **co reset** starts counting again.
Hard limits in code (never exceeded, a block outside them is refused): |bias| 20..400 mV, current <= 50 pA,
scan speed 10..700 A/s, pixel >= 0.7 A, range <= 4000 A.

```co_pick
bias_mV: 100              # sign = sample bias as in GXSM
current_pA: 10
speed_A_s: 380
range_A: 400
pixel_A: 1.0
scans_before_asking: 10      # fallback; the rules below normally ask first
```

**If no CO is picked up** -- rules the agent executes, in order, counted in pickup scans since the last `co on` /
`co reset`. One rule per line: `every|after <n> scans: <action>`. Actions:
- `tip_tune <depth> A [at <bias> mV]` -- Z-dip on clean Au far from the candidates to reconfigure the apex, also
  when base dF is good (better than -4 Hz); the next pickup scan follows. Deeper than 7 A: your click. Max 20 A.
- `pulse <V> V` -- bias pulse (GVP, relative dU, sign as given) on clean Au far from the candidates; then the next
  pickup scan. Hard limit +-4 V; above +-2 V: your click.
- `bias <mV> mV`, `current <pA> pA` -- change the pickup gap for the following scans (hard limits apply).
- `afm_test [<x> Hz]` -- short constant-height AFM test (1 mV) over a good-looking, homogeneous (non-spotty),
  isolated molecule on clean flat ground, >= 150 A from the candidates; bond contrast = CO tip -> type `co on`. Only
  when base dF at the reference gap is better than -x Hz (default 3.5) and the tip is stable, else skipped. The AFM
  steps (AFM mode, Z approach, CH scan) need your clicks. (operator, 2026-12-11)
- `ask_operator` -- stop and ask.
The block in the substrate section replaces the general one.

```co_pick_if_no_pickup
every 3 scans: tip_tune 5 A at 0 mV
# every 4 scans: pulse 2 V      # example: bias pulse (remove '#' to use)
after 8 scans: ask_operator
```

## Key points
- Precondition: a good metal tip first -- base dF better than about -4 Hz at the reference gap (100 mV / 10 pA) on
  clean terrace, no double tip, stable. Otherwise tip_tune first.
- A CO tip shows itself: CO molecules on the surface turn from faint dark spots (metal tip) into small spots WITH A
  HALO (ring); the image gets sharper; often an abrupt, persistent Z + dF step between scan lines at the moment of
  pickup. The operator confirms ("CO tip on now" in the Run tab).
- A CO can also be picked up SPONTANEOUSLY during ordinary STM scans at the reference gap (100 mV / 10 pA), with
  no pickup scan or tip action: 2026-12-12 the operator saw the halo on the CO spots in the last of a series of
  identical 200 A zoom frames (1 A/px), which the agent had not noticed. Look for the halo in EVERY STM scan while
  no CO tip is known. The halo need not be perfect or symmetric: a clear but asymmetric halo is good enough for an
  AFM test (operator). (operator, 2026-12-12)
- CONFIRMED (2026-12-12): that spontaneously picked-up, visibly asymmetric CO gave fully bond-resolved constant-height
  HR-AFM (1 mV, dF range about -16 .. +4 Hz) over a whole molecular cluster. Asymmetry of the halo is no reason to
  reject a CO tip: run the AFM test.
- Reference look of a near-ideal CO tip (operator, 2026-12-12, STM after the AFM session): an adsorbed CO imaged as
  a small, round, dark centre inside an evenly bright, round ring -- the ring of equal width and brightness all
  around (fully symmetric = ideal). The same tip that was clearly asymmetric at pickup looked almost symmetric
  after several hours of constant-height AFM: the CO can settle. Judge symmetry by the ring around a CO on the
  surface; a lopsided or one-sided ring = asymmetric CO (still usable, see above).
- Keep it: gentle scanning at the reference gap, no tip actions, keep away from tall objects and dense molecule
  areas; use it at once for the AFM targets (a CO tip is rare and short-lived). When it is lost (halo gone, dF step
  back): untick "CO tip on now".
- A good metal tip (-1 .. -2 Hz) does NOT always pick up CO. It may need frequent small touch-ups (gentle bias-pulse
  trains about -3.4 V x3 / 10 ms, or 5 A dips at 0 V) between pickup scans until AFM contrast appears. On 2026-12-11
  it took ~14 such touch-ups over a day at -1.4 .. -2.0 Hz. (operator + measured, 2026-12-11)
- With a CO tip the CO signature (halo) in STM is sometimes only marginal. When unsure, a short constant-height AFM
  test run (1 mV, over a molecule) decides: bond contrast = CO tip. (operator, 2026-12-11)
- For HR-AFM viewing, GXSM's Edge filter (a Laplacian-of-Gaussian convolution) with r = 7..10 brings out the bond
  contrast of the dF image. (operator, 2026-12-11)
- After a CO dose the head warms (to about 8 K) and settles with tau about 9 min; allow 30-45 min for Z drift.
- Environment: other molecules around can be picked up instead of CO (a "molecule tip"); keep the pickup area away
  from the target molecules and objects of interest (>= 150-300 A), and mostly avoid molecules while scanning for
  pickup.

## Substrate: Au(111)
(operator, 2026-12-03 .. 12-08)
- Pickup often happens by itself on a good tip while scanning at 10 pA / 100 mV, scan speed about 380 A/s, over
  CO -- after a fresh dose the CO is less coordinated and is picked up more easily.
- Lowering the bias to 70-80 mV can encourage the pickup.
- Mostly avoid molecules while scanning for CO. Seeking clean step edges (free of other molecules) helps in
  particular -- but that is not always possible on a crowded sample.
- CO on Au(111): with a metal tip only a very faint small dark spot (hardly visible); with a CO tip a tiny spot with
  a halo.
- Before HR-AFM: level the scan (fast X) -- important for constant height.
- Typical workflow, not a fixed recipe (operator, 2026-12-19): scan the SAME area several times at ~380 A/s (each
  pass is a new pickup chance), frames a bit larger, up to ~700 A, at 1 A/px or finer; then move on to NEW ground
  (fresh, less-coordinated CO) -- the agent goes to the adjacent tile, never re-using a tile of this CO hunt. Watch
  every scan for CO signatures (sudden sharpening, Z/dF step, halo on the CO spots) and for a slowly degrading tip
  (obstacles): stop when it gets blurry and fine-tune at a clean spot nearby, then continue the hunt.

```co_pick
bias_mV: 100
current_pA: 10
speed_A_s: 380
range_A: 600                 # up to ~700 A; pixel 1 A or finer
pixel_A: 1.0
repeats_per_area: 3          # passes over the same area before moving to the adjacent new tile
scans_before_asking: 10      # fallback; the rules below normally ask first
```

If no pickup (operator, 2026-12-09): reconfigure the apex with a 5 A dip at 0 V every few scans, even with a good
dF; a lower bias (70-80 mV) can help too.

```co_pick_if_no_pickup
# after 2 scans: bias 80 mV        # optional: lower bias to encourage the pickup (remove '#' to use)
every 3 scans: tip_tune 5 A at 0 mV
# every 4 scans: pulse 2 V        # optional: bias pulse up to +-4 V (remove '#' to use)
after 5 scans: afm_test 3.5 Hz    # no clear halo yet, good tip: AFM test decides (operator, 2026-12-11)
after 8 scans: ask_operator
```

## Other substrates
Not yet written: Ag(111), Cu(111), NaCl/Cu(111), ... have somewhat different strategies and options -- to be added
by the operator (one '## Substrate: <name>' section each).
