---
title: Data conventions and pitfalls
compact: false
topics: [none]
---
# Data conventions and pitfalls

## Key points
- Scan files `<base>NNN-[M-]X[p|m]-<Channel>.nc`: ZSmTopo (A), Current (nA), dFrequency (Hz). File numbers are NOT
  chronological (the autosave counter restarts after a gxsm4 restart and can overwrite older files): order by start
  time.
- Autosave writes the whole image buffer: rows not yet scanned hold the previous scan's data in repeat mode. Analyse
  only rows up to (now - scan start) / line time.
- SLS (sub-line scan) = scan program with a start inside the frame and shorter lines: only that window is fresh.
- Constant height is detected by the line residual (< 0.05 A; CH 0.005-0.03 A, STM 0.5-0.6 A); the header bias can be
  from after Shift-F3.
- The gxsm event log is the authoritative action record: StartScan / EndOfScan / Save / Update, every
  "ProbeVector Write" block is an action (GVP); the [pcNN] procedure defines it. dz > 0 V = tip DOWN.
- .vpdata: `date=` is the save time, not the execute time. Z glitches up to +945 A occur.
- The dF at the end of a GVP program is not a tip-quality value (Z often ends elsewhere).
- Lock-in: LockIn-X (phased, signed) and LockIn-Mag (magnitude); STS x-axis: commanded "Bias", not "Bias-Mon".
