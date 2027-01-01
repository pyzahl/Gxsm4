---
title: Instrument facts (4 K LT-STM/qPlus-AFM, GXSM4 + RPSPMC)
compact: false
topics: [afm]
---
# Instrument facts

## Key points
- Live monitor values (RPSPMC monitor block): Z is in DAC volts; Z in A = Z_V x Z HV gain (24) x z-piezo-av
  (7.9 A/V) = about 190 A/V. X/Y: 12 x 46 A/V. Z DAC range +-5 V.
- The monitor current is a noisy single value (2-5 pA read at a 10 pA setpoint); scan lines give a median of about
  12 pA. Judge the gap by the setpoint, not by the monitor current.
- Current amplifier saturates at about 10 nA. Current calibration 3.002 nA/V at the ADC, correct for both amplifiers.
- Amplifier and chain DC offsets (about -10 pA) are not a concern; the operator zeroes them when it matters.

## Noise
- 106.3 Hz line (4-16 pA) seen with both amplifiers = the tunnel-current pickup wire inside the STM head (routed or
  touching since the last service), intermittent. Not the amplifier. (2026-11-30)
- GVP/TS current at 2-4 kHz sampling is not anti-alias filtered: mains harmonics fold back as |n*fs - 60*k|
  (e.g. 19.2 Hz = 60x33 alias at 2 kHz). Check aliases before calling a line mechanical; prefer 10 kHz TS.
- Head suspension swing: modes 2.026 Hz and 2.152 Hz (beat 7.9 s).
- Active vibration isolation (TMC) can misbehave (e.g. after heavy rain); judge isolation in tunnelling, not open gap.
  Bias-dependence TS (0 / 0.1 / 1 V) separates capacitive pickup from contact/triboelectric pickup.

## Temperature
- SPM head base about 4.29 K. A CO dose warms the head to about 8 K; it settles with tau about 9 min, back to base
  after about 55 min; allow 30-45 min for Z drift. Warm periods up to 28 K = sample transfer after annealing.
