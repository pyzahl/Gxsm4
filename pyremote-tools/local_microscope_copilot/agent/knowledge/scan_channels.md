---
title: Scan channel assignment (gxsm4 Channel Selector)
compact: true
topics: [afm, explore]
---
# Scan channel assignment

## Key points
- The channel assignment is NOT fixed. The operator's usual default is **set "B"** (operator, 2026-12-22):

  | Ch | Mode | Signal (RPSPMC source) | Stored (AS) | Use |
  |---|---|---|---|---|
  | 1 | ZS-Topo | M X+ ZS-Topo [2] | yes | topography Z in A (master channel); the copilot uses it |
  | 2 | Current | X+ Current [4] | yes | tunnel current; the copilot uses it |
  | 3 | dFrequency | X+ dFrequency [8] | yes | AFM frequency shift dF in Hz; the copilot uses it |
  | 4 | Excitation | X+ Excitation [9] | AFM only | PLL amplitude-control excitation = dissipation |
  | 5 | Amplitude | X+ Amplitude [11] | no | oscillation amplitude (view only) |
  | 6 | Active (Phase) | X+ Phase [10] | AFM only | PLL phase = dF (frequency) regulation error |
  | 7 | Time-Mon | X+ Time-Mon [16] | no | pixel time since the scan GVP start, ns precision (FPGA) |

- "Stored" = AS (autosave) check box: only ZS-Topo, Current and dFrequency are normally saved. The other channels are
  displayed for a quick look and advanced information. In AFM runs the operator usually also stores Excitation
  (dissipation) and Phase (dF regulation error).
- Excitation: changes with tip-sample energy loss (dissipation); a jump marks a tip or contact change in AFM.
- Phase: residual error of the dF (PLL) regulation. Large or structured phase means dF did not track (scan too fast,
  PLL bandwidth too low, or a sudden tip change); then the dF image is not trustworthy there.
- Time-Mon: exact per-pixel acquisition time (ns, FPGA clock) since the scan GVP started. Useful in special cases:
  drift and creep vs time, time-resolved events, checking line timing and speed changes in a scan.
- Copilot: reads channels 1-3 only (ZS-Topo, Current, dFrequency; file names `...-M-Xp-ZSmTopo.nc`,
  `...-Xp-Current.nc`, `...-Xp-dFrequency.nc`). Do not assume a channel number: find a channel by its file name /
  mode, because the operator can change the assignment.
- Source numbers in [] are the RPSPMC signal indices shown in the Channel Selector "Info" column (set B, 2026-12-22).
- Live check (2026-12-22, scan 2015, read-only gxsm.chfname): channels 0-6 (0-based) = ZSmTopo (M = master),
  Current, dFrequency, Excitation, Amplitude, Phase, TimemMon (the file-name form of Time-Mon: '-' -> 'm',
  '+' -> 'p'); channel 7 not set up. File names exist for every set-up channel, stored or not: a name says
  nothing about the AS flag.
- Query: gxsm.chinfo(ch) / chinfo() for all (gxsm4 from 2026-12-22 on, gxsm4process.chinfo): mode, view, dir, AS
  flag, HwI source name/label/unit/mask, title, z_unit, file name -- read-only. Older gxsm4: only gxsm.chfname(ch).
- Channel names, HwI sources and file names are set up by the HwI at scan start (operator, 2026-12-22): query
  chfname/chinfo after a scan has started; a mode change in the Channel Selector shows up with the next scan.

## Role names
<!-- topics: none -->

The copilot finds its channels by ROLE (channel_roles.py), matched against the HwI signal names at scan start.
Add names of other HwIs / setups here (comma separated; '+', '-' and spaces are compared in gxsm file-name form).

| role | names |
|---|---|
| topo | ZS-Topo, Topo, Z-Topo |
| current | Current |
| df | dFrequency, dFreq |
| excitation | Excitation, Exec |
| amplitude | Amplitude |
| phase | Phase |
| time | Time-Mon |
