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
- Blunt apex: broad dark (attractive) contrast without bond resolution. #1 issue before CO or height tweaks.
- dF near -70 Hz in bad episodes = likely PLL rail / out of lock, not physical. dF frozen during contact = PLL unlocked.
- Tip outcome judgement needs image inspection (doubling, shadows, noise) plus dF; a simple rule disagreed with the
  operator ("much improved by image and noise" while dF said worse). Imprint shape != tip outcome.

## Z-dip imprints (Au(111), metal tip)
- 5-7 A dips at 0 V (peak current at the 9.9 nA amplifier limit): mounds about 2.5 A high, 20-30 A wide in 3 of 4
  cases. A good 12:23 dip on 2026-11-18: 2.95 A high, 22 A wide; a "non-perfect impact": 6.7 A, 45 A, beaded streak.
- Primary readout of a dip: Z with feedback on before vs after (dZ_fb > 0: tip longer/blunter, or pile-up).
- Conditioning cycle: dips build up the apex toward an "ideal amount"; after several build-ups a blob often falls off
  and the cycle restarts, ideally better.

## STS readiness
- Metallic-tip check on Ag(111): surface-state dI/dV step at -70..-82 mV (nominal -65 mV) in the phased LockIn-X.
