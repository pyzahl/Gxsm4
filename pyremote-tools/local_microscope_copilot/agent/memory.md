# SPM Agent Memory (learned facts, operator-approved)

The agent may PROPOSE additions to this file. The operator accepts or rejects
each one in the GUI. Every entry gives a date and its source.

## Statistics from history (experience dataset, 300 sessions, 2012-2026)

- Z-dips where the scans before and after were both at the reference gap
  (about 160 cases):

  | Dip depth | Effect on base dF |
  |---|---|
  | ≤ 10 Å | median change about 0 Hz |
  | > 20 Å | improved in about 77 % of 22 cases, median +2.6 Hz |

  These groups are small; the deep dips also started from blunter tips.
  (2026-12-03, `spm_experience.py`)
- Contact bias 0 V or positive: about 27–33 % improved, against about 13 % at
  negative bias. The groups are small and confounded. (2026-12-03)

## Session observations

- **2026-12-03, Au(111) / molecular sample, metal tip:**
  - Start at about −10 to −8 Hz.
  - 2× 5 Å dips at 0 V changed nothing.
  - 2× 25 Å dips with −0.2 / −0.3 V in contact: −8 to −6 Hz on the terrace.
  - The next scan measured −3.7 Hz.
  - The −2 Hz reading over a dip mound was an artefact of the mound geometry.
- **2026-12-04:**
  - A 7 Å dip at 0 V gave −5.5 to −4.5 Hz on flat Au.
  - 5–7 Å dips left mounds of about 2.2–2.9 Å, 20–30 Å wide, in 3 of 4 cases.
  - The PLL unlocked once: dF was frozen at −8.09 Hz throughout a dip.
- **2026-12-04, HR-AFM** with a bare metal tip at −3.7 to −4.5 Hz: no repulsive
  contrast up to about 50 pA over the twisted polymer. A CO tip is needed.
- **2026-12-04:** the second CO dose heated the head to 8.20 K peak; it was back
  to base about 55 min later.

## Recording conventions

- **Amplitude setpoint** (2026-12-07, operator):
  - 4 mV through Dec 4 (scans 352-376), 3 mV from about scan 490.
  - The mV value is the qPlus sensor signal after the amplifier chain (10^8 × 20, operator's note "10*8 x 20").
  - 4 mV is about 80 pm.
  - dF is recorded together with the amplitude and is not normalized; the force/distance relation is complex and
    left for later analysis.
  - The live monitor amplitude value (block index 44) read 9.3 at a 4 mV setpoint and 3.0 at 3 mV, so its unit or
    scaling is unclear. Use the setpoint from the scan file.

## Data pitfalls

- In repeat mode, autosaves contain the previous scan in rows not yet rescanned.
  Analyse only rows up to (now − scan start) / line time.
