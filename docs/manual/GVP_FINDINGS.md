# GVP findings: conditional jumps (VX), loops, PCJR = 0, full speed sampling

Date: 2026-12-26, status updated 2026-12-27.

## Status 2026-12-27

Fixed in GXSM4 `9aadc24` and RPSPMC `5461db3`, and tested on the FPGA development system:

| # | Fix |
|---|---|
| 7 | `gvp.v`: `X_GE` / `X_LE` removed, `X_value` is compared directly. Simulated, same program three times: 502, 502, 502 points |
| 11 | `PulseForm.v`: the programmed pulses are on the outputs. The counter `flip` is now a test mode |
| 12 | `rpspmc_hwi_dev.cpp`: sample order as in 5.2 |
| 13 | `axis_stream_srcs.v`: `fss_len <= 2` |
| 14 | `PulseForm.v`: idle state is DPv0 |
| 15 | `gvp.v`: new handshake between the GVP and the stream writer. Before, a row with one step per point sent no data points at all (found by simulation) |
| 5.5 | GXSM switches on the channels that HS-Ch-A and HS-Ch-B need |

The server also allows the full point rate with option FS (bit 5, was bit 6) and sends the decimation minus 1. The tooltip of the FB
column is corrected.

Hardware result: test signals of 8 and 16 MHz on IN2 are clean, with 16 samples per point and no gaps. HS-Ch-A follows the pulse
programs. **PCJR = 0 works on hardware:** an FS row that repeats itself (Nrep 3), also inside an outer loop, is seamless from pass to
pass. The measurement is shown in the manual, section "Full speed sampling and fast pulses".

Still open: 2 to 6, 8 to 10, section 4, the rest of 5.5, and two small points:

- `gvp.v` still has `store_out <= store;` in front of the new handshake block. In simulation this costs one point and some
  speed with 1 to 3 steps per point at decimation 1. At 128 ns per point (8 steps) there is no difference.
- The test mode `flip` is switched on by DPv0 + 8, but the GXSM entry is limited to 0..3.

The sections below describe the state **before** these fixes. Line numbers are from 2026-12-26.

Checked: `plug-ins/hard/rpspmc_*`, `plug-ins/hard/sranger_mk2_*`, the MK2/MK3 DSP sources, and from the RPSPMC tree
`rtl/gvp.v` and `rpspmc/src/spmc.cpp`.

How each point was checked:

- **[sim]** run in a simulation: the original `gvp.v` with Icarus Verilog, or GXSM's own functions compiled stand-alone
- **[read]** only seen by reading the code

These checks did not use a real FPGA, DSP or microscope. For hardware tests of the fixes see the status above.

## 1. Summary

| # | Finding | Effect | Checked |
|---|---|---|---|
| 1 | PCJR = 0 with Nrep > 1 on RPSPMC repeats the same row Nrep times | works, but each pass adds the full dZ, dU, ... again | sim |
| 2 | PCJR = 0 with Nrep > 1 on MK2/MK3 **stops the probe** after the first pass | later rows, e.g. the return ramp, never run | read |
| 3 | Row 0 as a SET vector with Nrep > 1 overshoots | bias 0.1 V to -1 V with Nrep 5 ends at -5.4 V | preview sim, server read |
| 4 | The sum check before Execute ignores loops | no warning for a forgotten PCJR | read |
| 5 | The preview does not mark the passes of a PCJR = 0 row | curve is right, marks and labels are missing | sim |
| 6 | VX jump with JR = 0 can run forever | the row restarts and creeps on, about 5 points per pass | sim |
| 7 | `X_GE` / `X_LE` are never cleared in `gvp.v` | after one stop at a limit the next test with the same OP stops at once | sim, fixed copy exists |
| 8 | Loop counter is checked before the VX jump | a condition on the row that closes a loop does not leave the loop | sim |
| 9 | Jump out of a loop does not reload its counter | only matters if the same program enters the loop again | C++ port of gvp.v |
| 10 | Preview, duration and section numbers do not know VX | wrong after any jump that is taken and is not +1 | read |
| 11 | Digital pulse outputs carry a test counter (`flip`), not the programmed pulses | RF switch lines toggle all the time | read |
| 12 | Full speed sampling: GXSM decodes the digital bits in the wrong order | HS-Ch-A is scrambled | sim |
| 13 | Full speed sampling: `fss_len` is one too small | one of N samples is lost per point, HS-Ch-B is shifted | sim, fix tried |
| 14 | Pulse former idle state is taken from a time, not from a value | state of the RF switch after the program depends on DPt0 | read |

Most relevant for the tip: 3, 4 and 6. Section 5 has 11 to 14.

## 2. PCJR = 0, level by level

PCJR = 0 only matters if **Nrep > 1**. With Nrep 0 or 1 there is no jump, so the default 0/0 is safe everywhere.

On **row 0**, 0 is the only valid PCJR. The writer also turns any invalid PCJR on row 0 into 0
(`-vector_index` = 0).

| Level | Code | What happens with PCJR = 0, Nrep = N > 1 | OK? |
|---|---|---|---|
| GUI entry | `rpspmc_control.cpp:2291` | range -16..0, so 0 is accepted without a hint | yes |
| Flow chart arrows | `rpspmc_control.cpp:739` | tests `< 0`; the drawing itself is commented out anyway | no effect |
| Sum check | `rpspmc_control.h:569` `check_GVP` | adds each row once, so N x dZ and N x dU are not seen | **no** |
| Program writer | `rpspmc_hwi_vectorgen.cpp:743` | 0 passes unchanged | yes |
| Duration | `rpspmc_hwi_vectorgen.cpp:759` | right, also for nested loops | yes [sim] |
| Event log | `rpspmc_hwi_vectorgen.cpp:1062` | row is not tagged "REP"; the numbers are logged correctly | cosmetic |
| C simulation | `rpspmc_control.h:601-692` | passes, points, end values and time are right | yes [sim] |
| Preview drawing | `rpspmc_hwi_vectorgen.cpp:928` | curve right, passes not marked, see 2.2 | partly |
| Mover preview | `rpspmc_gvpmover.cpp:1970` | same section test, but the mover only repeats with negative jumps | no effect |
| Send to server | `rpspmc_hwi_dev.cpp:1852` | sends Nrep-1 and 0 | yes |
| RPSPMC server | `spmc.cpp:884, 887` | passed on unchanged, but see SET vector in 2.3 | yes, except SET |
| FPGA | `gvp.v:506` | `pvc + 0`: same row again, N passes, then the next row | yes [sim] |
| Data reader | `rpspmc_hwi_dev.cpp:400, 996` | section number stays in step with the FPGA | yes |
| Plot, .vpdata | `rpspmc_hwi_eventhandling.cpp:759, 1157` | all data there, passes not separated, see 2.4 | partly |
| Built-in generators | scan, STS, mover | repeat only with negative jumps | not used |
| MK2 / MK3 DSP | `FB_spm_probe.c:568` / `:838` | 0 means "no valid next vector": **stop** | **no** |

### 2.1 Loop logic and C simulation

`next_section`, `calculate_GVP_total_number_points` and `simulate_vector_program` were taken unchanged from
`rpspmc_control.h`. They were compared with the original `gvp.v` for nine programs:

- Nrep 0, 1, 2 and 5 with PCJR 0
- Nrep 5 with PCJR -1
- a PCJR = 0 row as first row, and as last row
- a PCJR = 0 row inside an outer loop
- two PCJR = 0 rows in one program

The row order, points per row and Z after each row are identical in all nine. There is no endless loop and no off-by-one.
The fixed copy of `gvp.v` gives the same result.

| Program (first row, tested row, last row) | Points | Sections | End Z (units of one pass) | Marks in preview |
|---|---|---|---|---|
| 50, 100 with Nrep 0, 30 | 180 | 3 | 1 | 3 |
| 50, 100 with Nrep 2 / PCJR 0, 30 | 280 | 4 | 2 | 3 (should be 4) |
| 50, 100 with Nrep 5 / PCJR 0, 30 | 580 | 7 | 5 | 3 (should be 7) |

### 2.2 Preview

A new section is recognised by `pcp != pc`. A row that repeats itself keeps the same `pc`, so for all its passes together:

- there is one section line and one time label
- the loop count is shown once, for the first pass only
- the value labels at the end of each pass are missing
- the "stop at 50 sections" limit counts them as one

Fix: also start a new section when the loop count changes: `pcp != pc || ilp != il`. Reset `il` to 0 before each
simulate call, because `simulate_vector_program` only sets it after the first row.

### 2.3 Effects on the tip and the bias

**Forgotten PCJR.** With Nrep = 5 on the last row of a loop and PCJR left at 0, only that row repeats. For a down/up pair
with dZ = -2 and +2 the result is one step down and five steps up, net +8 instead of 0. `check_GVP` adds up
-2 + 2 = 0 and does not warn. With the signs swapped the net move is -8. One of the two goes toward the sample.

**A correct loop can also be missed.** The same check is blind to any loop that has a net dZ or dU per pass. This is not
special to PCJR = 0.

**SET vector on row 0.** The server works out "target minus actual" once, when the row is written (`spmc.cpp:700`).
The FPGA then adds this difference on every pass:

- example: bias 0.1 V, target -1 V, difference -1.1 V, Nrep 5: the end is 0.1 - 5 x 1.1 = -5.4 V
- the same happens with a later loop that jumps back to row 0, not only with PCJR = 0
- the preview does show the overshoot, the sum check does not
- the reference ramp GXSM calculates for U (`rpspmc_hwi_eventhandling.cpp:1480`) uses the full target value, not the
  difference, from the second pass on. The measured bias channel is not affected.

Rule until this is caught in the code: keep Nrep at 0 on a SET row, and let loops start at row 1 or later.

### 2.4 Recorded data

All points of all passes are recorded. What does not see the passes:

- section list for the plot colours: new entry only if the section number changes
- "Position Vector List at Section boundaries" in the .vpdata file: needs a new block **and** a new section number

What does separate them:

- the `Block-Start-Index` column in .vpdata: it changes with every pass
- the header list at the end of the .vpdata file: one line per pass

So scripts should split repeated rows by `Block-Start-Index`, not by section number.

### 2.5 MK2 and MK3

Both DSP programs test `if (probe.vector->ptr_next)`. With 0 they set `probe.stop = 1` in the first repeat. The GXSM writer
for the DSPs accepts 0 just like the RPSPMC one (`sranger_mk2_hwi_vectorgen.cpp:1064`). Its duration still counts all
N passes, so the time shown is too long as well.

The same GVP table therefore gives **N passes on RPSPMC, but one pass and an early end on MK2/MK3**. To repeat one row
on all controllers, put a short neutral row before it and close the loop with a row after it.

### 2.6 Suggested handling

PCJR = 0 is useful on RPSPMC ("repeat this row") and the FPGA does it correctly. I would keep it and make it visible:

1. `check_GVP`: follow the loops, so the warning shows the real net dZ and dU. This catches a forgotten PCJR.
2. RPSPMC writer: warn if row 0 is a SET vector and is repeated, by itself or by a later loop.
3. MK2/MK3 writer: warn, or refuse, if Nrep > 1 and PCJR = 0.
4. Preview: mark each pass (2.2). Log: tag the row "REP" also for PCJR = 0.
5. Tooltip for PCJR: "0 = repeat this row (RPSPMC only)".

## 3. Conditional jumps (VX)

### 3.1 Old compare result is not cleared [sim]

`X_GE` and `X_LE` (`gvp.v:480`) keep their value from the last test. The test uses the value of the step before. After a
run that stopped at its limit, the next row with the same OP stops after 5 points, also in the next program.

- original, same program three times: stops after 503, **5**, 503 points
- fixed copy: 503, 503, 503

The fix clears both when a vector is loaded. It costs one extra internal step before a stop. Simulated only: not built with
Vivado, no timing check, not on hardware. `gvp_z10pwm.v`,
the stripped-down variant for a smaller FPGA and a demo system, is not affected: it has no conditional jumps (code commented out).

Work-around without the fix: a short row with the same OP and a VAL that cannot be reached, in front of the test row.

### 3.2 JR = 0 can loop forever [sim]

The same question as PCJR = 0, but worse. JR (`gvp-xjmpr`) is relative to the row, and its default is 0. When the condition
is met with JR = 0, the row starts again. If the condition is still true, it stops after about 5 points and starts again,
without end:

- OP 1, JR 0, condition stays true: more than 2800 passes, not finished when the test ended
- OP 5 (always), JR 0: the same, always endless
- same program with JR +1: finishes

On every pass the vector moves on for those few points. A Z ramp that should stop at the limit then **creeps on past it**
until Abort. Suggested: warn or refuse if a VX row has OP 1, 2 or 5 and JR = 0.

### 3.3 Order of loop and jump

- At the end of a row the loop counter comes first, then the VX jump (`gvp.v:506`). If the row that closes a loop has a
  condition too, the condition only cuts the current pass short. The loop goes on. [sim]
- To leave a loop on a condition, put the condition on another row inside the loop. [sim]
- After such a jump the loop counter is not reloaded. If the same program enters that loop again, it continues with the
  old count. Execute rewrites all rows, so the next run is fine. [C++ port of gvp.v]
- JR out of the program: neither the server nor the FPGA checks the target. [read]

### 3.4 Timing of a stop [sim]

- A test starts after the first 3 points of a row, so a row always has at least 5 points.
- The stop comes 1 to 2 points after the limit is passed.

### 3.5 VAL is in volts at the FPGA [read]

5 V is full scale. The server does not limit VAL, so anything beyond +/-5 V overflows.

| Signal | VAL for a wanted value |
|---|---|
| Current | current x preamp gain |
| IN2 | value x 5 |
| dFrequency | 3.277e-4 V per Hz |
| Excitation | 0.005 V per mV |
| Amplitude | 1.953e-5 V per mV |
| Phase | 8.52e-5 V per degree |
| Lock-in | x 1 |
| ZS-Topo | sign inverted |

Valid channel index CI is 0 to 13; 14 gives 0.

### 3.6 GXSM does not know VX jumps [read]

- Preview, duration and sum check always show the program without any jump.
- The data reader numbers the sections with `next_section`. After a jump that is taken and is not +1, the section numbers
  in the data are wrong, and so are the reference ramps calculated from them.
- An early stop leaves the rest of the Z ramp undone. The fixed return ramp then ends at a different Z. This offset adds up
  from run to run.

## 4. Other points found on the way [read]

- `gvp_preview_draw_function` (`rpspmc_hwi_vectorgen.cpp:912`): `anno_tyy` has room for 6 channels, but 8 can be switched on.
  With 7 or 8 on, values are written into the next entry, and past the array end if there are 20 labels.
- Same function, line 1004: `anno_tyy[i+k][0]` should be `anno_tyy[i][0]`. Labels of the second and later channels are at the
  wrong time, and it can read past the end of the array.
- `GVP_zero_all_smooth` (`rpspmc_control.cpp:2848`): sets the SET option without the component mask (bits 16-23), so the server
  should move nothing to zero.
- PCJR range is -16..0, but a program can have 24 rows. A loop from row 17 or later cannot reach row 0.
- Scan program: Y ends one line below the image, because the step to the next line is also done after the last line.

## 5. Full speed sampling (FS, bit 5) and digital pulses

Work in progress by design. RPSPMC tree at f6c932a, `rtl/axis_stream_srcs.v`, `rtl/PulseForm.v`.

### 5.1 Test signal on the outputs [read]

`PulseForm.v:417` has `assign digital_pulse = { flip };`, a 4-bit counter that runs at 125 MHz and restarts at each vector. The intended
line, with `dpulse_val_set`, is commented out below it. In the project files `rc-rpspmc-project-htd-lckdc-r.tcl` and `...-lck-dcf-2k.tcl`,
bits 0 and 1 also go to the differential outputs (`daisy_p_o`, `daisy_n_o`). So with this code the RF switch lines toggle at 62.5 and
31.25 MHz all the time. Not checked: which bitstream is loaded on the instrument.

As a test pattern it is useful: a correct HS-Ch-A shows a clean ramp 0..15.

### 5.2 Sample order in GXSM [sim]

The FPGA shifts, so the newest sample is always in the lowest 4 bits. `rpspmc_hwi_dev.cpp:2093-2101` reads it like a ring buffer, with an
offset `fss_n` (used as a bit number), and oldest first. Result with a known pattern: about 90 % of the digital samples are wrong.

In the same place `chNs[]` is signed. If bit 31 of X is set, the sign fills the whole Y half with ones.

Order that gives the right values, for sample k of `fss_len`, with `j = fss_len-1-k` and j < 16:

    guint64 d = ((guint64)(guint32)chNs[1] << 32) | (guint32)chNs[0];
    digital = (d >> (4*j)) & 15;
    const int rf[4] = { 14, 15, 4, 5 };
    in = (gint16)((((guint32)chNs[rf[j/4]] >> (8*(j%4))) & 0xff) << 8);

`fss_n` is not needed. The RF part in GXSM is right only if `fss_len` is exactly 16.

### 5.3 One sample lost per point [sim]

With N clocks between two points, the FPGA reports `fss_len` = N-1. The clock after sending is not counted: `fss_len <= 1` in
`axis_stream_srcs.v:300` should be `fss_len <= 2`. With this and the order above, the traces are complete and correct for N = 8, 12 and 16:

| N | original FPGA, GXSM: wrong digital / RF | corrected both: wrong / gaps |
|---|---|---|
| 8 | 89 % / 100 % | 0 / 0 |
| 12 | 92 % / 100 % | 0 / 0 |
| 16 | 93 % / 100 % (one sample late) | 0 / 0 |

For N > 16 the older samples are not in the buffer. GXSM then repeats values; it should leave them out.

### 5.4 Idle state of the digital program [read]

`PulseForm.v:312`: after the last position, `dpulse_val_set <= AB_dpulse_pos[0][ab]`, the two lowest bits of a **time**. Probably
`AB_dpulse_val[0][ab]` was meant. No effect while the test signal is on the outputs.

### 5.5 Smaller points [read]

- The A/B parameter set of the pulse former is chosen by option bit 0 (`gvp.v`, `dlck_ab`). This is also the feedback bit: feedback held
  means set B. "Write A" alone therefore has no effect in rows with FB off.
- Tooltip of the RF option: describes an older layout. In the FPGA, bit 6 selects IN1 instead of IN2.
- HS-Ch-A and HS-Ch-B do not switch on the sources they need (XS-Mon, YS-Mon; Current, IN2-RF-FIR, S15, S16). If they are missing,
  the trace is made from old values.
- With FS the server no longer limits the point rate to what the DMA can carry.
- `rpspmc_pacpll.cpp:638`: RepPer has the same id as DPt3 (`PULSE-FORM-DPT3`), so they share the remote id and the stored settings.

## 6. Files

In the folder `gvp-xflag-fix/` (not in git). The patches are superseded by RPSPMC `5461db3`.

- `HANDOVER.md`: start here
- `gvp-xflag.patch`: the fix from 3.1; `gvp.v.fixed`: `gvp.v` with it applied
- `run.sh`: runs all tests on the original and the patched code, about 15 s
- `tb_conditions.v`, `tb_pcjr0.v`, `tb_jr0.v`: test benches; `gxsm_sim.cpp`: the GXSM functions
- `fss/`: test bench and decoder for section 5, own `run.sh`
- `out/`: results of the last run
