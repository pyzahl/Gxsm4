---
title: Tip diagnostics
compact: true
---
# Tip diagnostics

## Key points
- Base dF only at the reference gap (100 mV / 10 pA) on flat terrace. Over a dip mound the sample geometry adds to
  the signal (e.g. -2 Hz on the pile vs -6..-8 Hz beside it). (2026-12-03)
- Abrupt, persistent row-to-row step in Z together with a dF step = tip change candidate (validated: scan 337 row
  1485, Z +42 pm, dF +0.93 Hz). Rows not yet rescanned in a repeat scan hold old data: cut at rows done.
- Double tip / shadow: averaged image around bright isolated features (feature PSF). A one-sided tail (tail
  asymmetry > 3, e.g. offset (-6,-6) A) = shadow; good scans 0.3-1.4 and round. Autocorrelation alone missed it.
- The operator judges degradation by the CHANGE, not only the absolute class: e.g. base dF -3.1 -> -3.6/-4.0 Hz
  after touching a small molecule at a step edge already calls for a small fine tune before more maps. (operator,
  2026-12-08)
- Tip shape and stability are only seen indirectly: image quality (clear edges, no shadows) and the force/dF
  signature. Base dF -4 Hz is a rule of thumb, not a hard line: -4 .. -4.5 Hz can still give good results, case by
  case from the image. A small dF drift within one scan (e.g. -0.5 Hz while base dF stays near -3.7 Hz) is no
  reason to tune. (operator, 2026-12-09)
- Below about -4 Hz, the operator's best indicator is the image itself: edge sharpness and no shadow. The
  ultimate sign is CO popping on: details suddenly get very crisp. A tip can still be a bit changing yet keep
  imaging fine. Sometimes a shadow remains and needs further fine-tune iterations (small steps, re-check).
  (operator, 2026-12-17)
- Tip judgement = dF AND image (operator instruction, 2026-12-17): use the image measures alongside base dF --
  feature PSF core diameter (edge sharpness; smaller = sharper, compare within the same session/pixel size) and PSF
  tail asymmetry (> 3 = shadow / double tip). Blurred or shadowed images call for tip fine-tuning even when dF is
  missing or looks fine; sharp, shadow-free images at -4 .. -4.5 Hz need no tuning. The operator setting
  (degraded / ok) still overrides both.
- If the base dF cannot be measured (e.g. no flat-terrace mask), that is "unknown", NOT "ok": judge from the image
  or ask the operator. On 2026-12-17 a -9..-14 Hz tip went unflagged for two survey scans because the measurement
  came back empty. (2026-12-17)
- A coarse move / new site does not change the tip state. Only incidents do (e.g. landing on a "booby trap" after a
  blind move) -- and those show in the measured hints of the next scans. (operator, 2026-12-09)
- Blunt apex: broad dark (attractive) contrast without bond resolution. #1 issue before CO or height tweaks.
- Big tip change -> check the dF zero: after a -4.9 V x3 (10 ms) pulse train (684-VP001, 2026-12-11) dZ_fb was
  +80 A, the Z noise rose 0.05 -> 4.5 A, and the base dF at the gap read +2.0 Hz (685/686; before -2.0 Hz). A
  positive dF at the STM gap is not physical for a metal apex; most likely the free resonance shifted (mass change at
  the apex). After any action with |dZ_fb| of tens of A: re-check dF retracted (> 50 A), re-zero if off by > 0.3 Hz
  (ask the operator), and only then judge the tip. (measured, 2026-12-11)
- Large-scale (macro) double tip: a second, blunter apex tens to hundreds of A away. It shows visually only near steps
  and especially multi-steps (doubled / ghost step edges at one fixed offset), adds background noise, and changes the
  base dF only a little when the lowest (main) apex is very good. Constant-height AFM uses the lowest apex, so it can
  still work. Check: ghost steps at the SAME offset at several steps, or a shoulder at a fixed distance in step
  profiles; single moderate steps may not show it. Treatment is the operator's call. (operator, 2026-12-08; maps
  513/521: no fixed-offset ghost found at single steps -- inconclusive)
- Macro double tip, strongest test: zoom far out (1000-2000 A frames) over earlier dip sites. Each Z-dip also presses
  the second apex into the surface, so every dip leaves TWO imprints at the same offset vector -- the second one is
  outside the small frames ("not visible nearby"). Mound pairs with a common offset = proof, and give the apex
  separation and direction. (operator, 2026-12-08)
- dF near -70 Hz in bad episodes = likely PLL rail / out of lock, not physical. dF frozen during contact = PLL unlocked.
- Tip outcome judgement needs image inspection (doubling, shadows, noise) plus dF; a simple rule disagreed with the
  operator ("much improved by image and noise" while dF said worse). Imprint shape != tip outcome.

## Z-dip imprints (Au(111), metal tip)
- 5-7 A dips at 0 V (peak current at the 9.9 nA amplifier limit): mounds about 2.5 A high, 20-30 A wide in 3 of 4
  cases. A good 12:23 dip on 2026-11-18: 2.95 A high, 22 A wide; a "non-perfect impact": 6.7 A, 45 A, beaded streak.
- Primary readout of a dip: Z with feedback on before vs after (dZ_fb > 0: tip longer/blunter, or pile-up).
- Conditioning cycle: dips build up the apex toward an "ideal amount"; after several build-ups a blob often falls off
  and the cycle restarts, ideally better.

## Tune ledger 2026-12-09 .. 12-11 (Au(111) session, A = 3 mV; base dF at 90-100 mV / 10-16 pA)
- 12-09: 5-7 A dips at 0 V: dZ_fb +2..+14 A; 15 A dip +21 A; major clean-up (-2.5 V/500 ms pulse + 35 A dip) +226 A.
- 12-10 afternoon, tip at -4.7..-5.0 Hz: 5 A dips and one 8 A dip (0 V, ramp 33 s) gave -3.8 Hz (614-616), but the
  next 5 A dip took it back to -4.8/-4.9 Hz (617/618): single small dips are a random walk at this level.
- 12-10 night: dF -9.6 Hz (630, blunt; the incident fell between the CH-AFM maps 625 and 630). Pulse train -3.4 V x3
  (10 ms, at Z -1 A) + 8.3 A dip at 0 V (dZ_fb +14 A) -> -1.4 Hz next morning (635): one pulse + dip rescued a blunt tip.
- 12-11: tip stayed -1.4 .. -2.0 Hz all day (-0.8 Hz at 80 mV / 14 pA, 671/672) through 8 pulse trains (-3.4 V x3,
  once -3.9 V) and six 5-6 A dips at 0 V used as CO-pickup touch-ups: dZ_fb of those small actions was only -0.5 ..
  +4 A, i.e. gentle actions keep a good apex good.
- Bias-pulse trains alone (Z -1 A, 10 ms) consistently give dZ_fb -0.2 .. -0.4 A (slight shortening) at -3.4 V;
  -4.9 V x3 gave +80 A and an unstable tip (see above): -4.9 V is a "major" action, not a touch-up.

## STS readiness
- Metallic-tip check on Ag(111): surface-state dI/dV step at -70..-82 mV (nominal -65 mV) in the phased LockIn-X.
