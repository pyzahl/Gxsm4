---
title: Tip diagnostics
compact: true
topics: [tip]
---
# Tip diagnostics

## Key points
- What to do with a bad tip, step by step: procedures/tip_recovery.md (tests, double-tip check, when to go one level up).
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

## Where does dF noise come from? (measured, 2026-12-31)
<!-- topics: afm, tip -->
- Compare the noise on bare metal with the noise over the molecule in the SAME image. Same everywhere = instrument
  (amplitude, PLL filters, external). Much stronger over the molecule = apex or loose CO.
- Compare settings with the last good image first: amplitude setpoint, dF filter, PLL filters, pixel time. dF noise
  goes as 1/amplitude (5 -> 3 mV: x1.7). Base dF values are only comparable at the same amplitude.
- Spectrum along the lines on bare metal: a bump at one frequency = electronic or mechanical source (mind aliasing at
  1/(2 x pixel time)); flat and higher = amplitude or filter bandwidth.

**LN2 shield just filled?** The microscope is usually noisier after a top-off until equilibrium, most of all with the
level near the top. That is why the operator stops at about 80 %. From there it should stay quiet down to empty. So:
streaks in the first hours after a fill = wait, no tip work. Streaks at a low level have another cause. (operator,
2026-12-31; one case measured: fill to 91 %, streaks for about 7 h, then calm.)

**Outside or tip? Camera check.** Watch the tip in the live camera view. Outside pulses start a slow swing (below 1 Hz)
of the suspended stage that is visible there. Camera picture still + unstable STM = suspect the tip itself: loose
"fuzz", a larger particle, or a molecule fragment hanging on it. The camera only sees about 1 um, so a still picture
does not exclude picometre vibration; compare bare metal and molecule too (noise only on the molecule = tip). All this
is indirect evidence: say how sure you are and do not claim a cause as proven. (operator, 2026-12-31)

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

## Tune ledger 2026-12-18 .. 12-19 (Au(111) chevron session, A = 5 mV; base dF at the reference gap)
The operator's own manual tunes -- the model for the agent's gentle ladder (spm_goals._gentle_next_depth,
spm_agent rule policy). All dips at 0 V, ramp ~30 s, peak current at the 9.9 nA limit, net dZ_fb only -2 .. +4 A.
- 12-18 11:15/11:17: -5.1 Hz (shadow flag) -> 4.7 A dip -4.8 Hz -> 6.9 A dip **-2.2 Hz** (one good dip can jump).
- 12-18 13:21-13:35: 7.0, 7.2, 6.0 A dips at three fresh spots: -4.1 -> -3.9 -> -3.9 -> **-3.2 Hz**.
- 12-19 20:07: -5.4 Hz with a blurred image (PSF core 19 A): pulse train -3.4 V (10 ms, Z -1 A) + 5 A dip at the
  same spot -> -4.4 Hz, PSF 13.7 A.
- 12-19 21:19-22:40: one dip per check scan, 5.1, 5.4, 5.05, 6.2 A: -6.4 -> -4.4 -> -4.3 -> -4.1 -> **-3.96 Hz**,
  PSF 12.5 -> 10.8 A (sharper). Shadow flag gone by 1043. Small steps (0.15 .. 0.5 Hz) that add up.
- Lessons: stay at 5..7 A at 0 V; repeat a depth while it helps, even a little; a fresh clean spot for every dip
  (>= 50 A from earlier dips); a pulse train first when the image is blurred/shadowed or dF is worse than ~-5 Hz;
  never deeper than ~7 A for touch-ups -- after two no-gain 7 A dips and one pulse train, ask the operator.
  Check scans: 430..900 A frames at 100 mV / 10 pA (the 84 mV / 17 pA scans are closer: dF not comparable).
- Ready for CO pickup at about -4 Hz with a sharp image (PSF core <= ~11 A, no shadow) at A = 5 mV.
- 12-13 .. 12-16 base dF values read ~0 Hz (not comparable -- PLL/amplitude setting different); not used.

## STS readiness
- Metallic-tip check on Ag(111): surface-state dI/dV step at -70..-82 mV (nominal -65 mV) in the phased LockIn-X.
