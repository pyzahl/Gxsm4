# Sequence commands (steering box)

Type any of these commands in **Steer the agent**, in any order and as many as wanted, separated by `;`, `,`,
`then` or `->`. Examples: `stop; tune; hyperjump; continue`, `zoom #3; afm`, `bias 80 mV; current 10 pA; start`.
The agent runs them one after the other; each one finishes ("done when") before the next starts.
Own notes: `notes`, `note ok n3`, `note wrong n3`, `note <text>`. `confidential on` / `off`: nothing / something may go to the
online model; `confidential` shows what was sent.
Control: `seq help` (this list), `seq` (status), `seq resume` (after a stop), `seq cancel` (or PAUSE).

Always needed: Scan watch on, Arm agent actions, auto-confirm. Every step still goes through the control-level,
arm, operation-lock and XY gates; level-2 steps (AFM mode, Z approach) always wait for your *Execute next step*
click -- the sequence waits and goes on by itself after it. A stopped step stops the sequence.

This table is read by the copilot (copilot_agent/sequence.py) and by the language model that turns plain speech
into these commands. Edit names, aliases and texts freely. The **skill** column must be one of the skills the
code knows: stop_scan, start_scan, zoom, survey, tip_tune, tip_check, co_pick, level_check, afm_mode, to_stm,
auto_z, quiet, creep, ring_test, afm_image, bias, current, hyperjump, new_site, afm_here, continue_plan. Rows with an unknown skill are ignored (and
reported). **argument**: "-" = none; otherwise what follows the command word.

| command | aliases | skill | argument | what it does | done when | needs |
|---|---|---|---|---|---|---|
| stop | stop scan, halt | stop_scan | - | stop the running scan and drop the pending plan | at once | - |
| start | start scan, scan | start_scan | - | start a scan with the current settings (scan sanity checks: auto save on, repeat off) | the scan runs | - |
| zoom | zoom to, zoom on, look at | zoom | target: #N (live picture), Pnn (candidate), Onn (operator target) or x y [size] in A | frame the target (STM scan policy: pixel, speed) and scan it | the zoom scan has finished | - |
| survey | next survey, survey scan, map, next map | survey | - | the next survey frame of the goal's map (fresh, unexplored area) | the survey scan has finished | a goal with a map |
| tune | tip tune, tune tip, tune up, tune up tip, fine tune, tip fine tune, sharpen | tip_tune | - | tip fine tune at a clean flat spot (>= 300 A from candidates): gentle dips at 0 V, re-measure scan after each | the tip state is no longer degraded (re-measure good); after 8 rounds it asks you | auto-approve fine-tune dips (else each dip waits for your click) |
| tipcheck | tip check, check tip, measure tip | tip_check | - | tip check scan on bare Au at the reference gap (base dF, new tip reference) | the check scan has finished | - |
| copick | co pick, co, get co, pick co, co tip | co_pick | - | one CO pickup round (CO area pass; next tile after the passes) | the pickup plan and its scan have finished | a goal with CO pickup settings |
| level | level check, leveling, level scan | level_check | optional: `y` / `slow` / `other` (the other axis: rotation -90 deg on the fly) or an angle (e.g. `-90`) | level check of the running scan and correction (learned sign). With `y` or an angle: rotates the running scan, waits 32 lines, levels that axis, rotates back | the check (and correction) is done, rotation restored | a running scan (STM) |
| afm | stm to afm, afm mode, to afm, constant height | afm_mode | - | STM -> constant-height AFM (as Shift-F4): Z ref = averaged Z, bias 1 mV, current level 0.1 nA, then Z approach until the current peaks | both level-2 steps are done (your clicks) | tip on the molecule (e.g. after `zoom`), CO tip for bond resolution |
| stm | to stm, afm to stm, abort to stm, retract | to_stm | - | back to STM: safe retract like Shift-F3 (constant height off) | at once | - |
| autoz | auto z, adjust z, z adjust, ring z, auto adjust z | auto_z | - | auto Z in AFM by the image ("ring signature": far / close / good dF judgement): Z down while far, back up half a step when close | auto Z has stopped (good, smallest step or floor reached) | AFM mode, control level 2, AFM hold off |
| quiet | wait quiet, wait until quiet, noise check | quiet | - | wait in STM until the parked Z noise is below max_z_noise_A (one value per minute) | 3 quiet values in a row; stops after 60 min | STM mode |
| creep | creep check, z creep, wait for creep, settle | creep | - | compare the last two scans of the same frame: Z creep at the same spot; above max_creep_pm_h repeat the frame | creep below the limit; stops after 6 frames | STM mode |
| ringtest | ring test, height series, co test, find height | ring_test | - | short AFM windows (28 A, ~15 min each) from the dF minimum inward, over-current guard on; picks the height with the clearest rings | height found; no rings or a failure: back to STM and stop | AFM mode after `zoom; afm`, control level 2, CO tip |
| afmimage | afm image, hr afm, final afm, long afm | afm_image | optional: size in A (20 .. 80, default 50) | AFM image at the height of the ring test, guard on | the image has finished (back to STM unless the next command needs AFM) | `ringtest` before it |
| bias | set bias, sample bias | bias | value with unit: 80 mV, 0.1 V | set the STM bias, with the guards below | at once | STM mode |
| current | set current, setpoint, current setpoint | current | value with unit: 10 pA, 0.02 nA | set the STM current setpoint, with the guards below | at once | STM mode |
| hyperjump | hyper jump, hj, jump, coarse jump, new area | hyperjump | - | retract, coarse move to a fresh site, re-approach, new site | the hyperjump plan has finished (new site set) | Allow XY coarse motion (the sequence waits for it) |
| newsite | new site | new_site | - | mark a new site (coarse move done by hand): clear the map memory | at once | - |
| afmhere | afm here, stay afm | afm_here | - | AFM windows over the features of the current frame (stays here) | the AFM plan has finished | AFM mode (CO tip) |
| continue | continue search, continue plan, search, resume search | continue_plan | - | hand back to the goal plan (next playbook step) -- ends the sequence | at once (the goal plan carries on) | - |

## Jobs in plain words

`job <sentence>`, for example *job see the marked spot, get a CO tip and make the best AFM image*. The place comes from a GXSM
rectangle ("marked"), `#N`, `Onn`, `Pnn` or `x, y`. The job card comes back; `job go` starts it and is also the OK for
the two AFM steps of this job. Then the agent works alone: CO pickup, zoom, creep, quiet, AFM, ring test, image, STM.

| Line | Meaning |
|---|---|
| `job` | state and the last progress lines |
| `job go` / `job cancel` | start the card / drop the job (sends nothing) |
| `job resume` | after a hold (PAUSE, you started or changed something): starts again with the overview |
| `job watch my scan` | only looks at a scan you run and reports; works while the agent is paused |

After a failure: coded rule first, then the local model, then the external one. Each may only pick one of the listed
options. Dips need 'auto-approve fine-tune dips' and the word "tip" in the sentence. No pulses, no coarse moves.
Report: `gui_outputs/jobs/<id>.md`; questions and answers of the models: `logs/model_router.jsonl`;
everything sent to the external model: `logs/external_calls.jsonl`, with the pictures. After a job the agent writes own notes.

## Adaptive AFM: what to do when something does not fit

Standard job on one place with a CO tip:
`zoom X Y 50; creep; quiet; afm; ringtest; afmimage 50`. Several places: repeat it with the next `zoom`.

| Result | Next |
|---|---|
| `afm` refused, Z not quiet | `quiet; afm`. Same noise on bare metal = outside noise, do not touch the tip |
| `creep` still too high after 6 frames | scan something else in STM, try later; no constant height |
| no dF minimum, current stop came first | the spot conducts strongly or the tip is blunt: another ribbon piece, then a tip check |
| `ringtest`: no rings | repeat once on a clean single ribbon; again no rings -> new CO (`copick`) |
| `ringtest`: too close | nothing to do, it stops and keeps a height further out |
| guard lifts in the image | bright joint or tall spot in the frame: smaller window beside it |
| `afmimage` good | `stm`, next place |

The height reference is always the dF minimum. The far / close / good image judge is only an opinion: it called two of
the best images (#2431, #2514) "far".

## Bias / current guards

The values below are read by the code (copilot_agent/sequence.py) whenever the file changes; edit them here.
The code keeps hard bounds (min bias >= 5 mV, min setpoint >= 0.1 pA, closer factor 1.5 .. 100), so an edit
cannot switch a guard off. The Level-1 limits (|bias| <= 1 V, setpoint <= 0.05 nA) are in
microscope_controller_config.json ("level1_max_abs_bias_V", "level1_max_current_nA") and apply as well.

| guard | value | meaning |
|---|---|---|
| min_bias_mV | 20 | STM bias at least this in magnitude (lower under feedback = tip very close; AFM goes via `afm`). Values below 20 have no effect: the copilot recognises constant-height AFM by \|bias\| < 20 mV (constants.AFM_DETECT_BIAS_V) |
| min_current_pA | 1 | setpoint at least this |
| max_closer_factor | 10 | gap conductance (setpoint / bias) may rise at most this factor per command (10x = ~1 A closer); farther away is always allowed |
| max_z_noise_A | 0.35 | parked Z noise (highest - lowest of ~12 readings) up to which AFM mode is entered |
| max_creep_pm_h | 10 | Z creep up to which constant height starts (long images: 1 is the goal) |
| height_step_A | 0.15 | step of the ring test |
| max_below_min_A | 0.45 | deepest height below the dF minimum, for the ring test, the image and auto Z |
| afm_guard_pA | 330 | over-current guard of the AFM windows: lifts 0.1 A |
| afm_guard_lifts | 4 | after this many lifts the scan is stopped |
| afm_bias_mV | -7 | bias in AFM mode (against the ~+10 mV junction offset, measured 2026-12-30) |
| afm_level_nA | 0.3 | current level (limiter) in AFM mode |

Also always: bias / setpoint changes only in STM -- in constant-height AFM they are refused, `stm` first
(AFM-mode safety rule, 2026-12-14).

## Planned (not yet a command)

- a survey frame over unknown bright spots before the long image (by hand on 2027-01-01: showed that a bright bump was
  electronic, not a height).
- **sts** at a feature / location: tip to the target, previous bias / setpoint adjustments, STS-GVP (dI/dV), back.
