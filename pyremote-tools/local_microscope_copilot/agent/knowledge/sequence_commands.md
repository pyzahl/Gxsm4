# Sequence commands (steering box)

Type any of these commands in **Steer the agent**, in any order and as many as wanted, separated by `;`, `,`,
`then` or `->`. Examples: `stop; tune; hyperjump; continue`, `zoom #3; afm`, `bias 80 mV; current 10 pA; start`.
The agent runs them one after the other; each one finishes ("done when") before the next starts.
Control: `seq help` (this list), `seq` (status), `seq resume` (after a stop), `seq cancel` (or PAUSE).

Always needed: Scan watch on, Arm agent actions, auto-confirm. Every step still goes through the control-level,
arm, operation-lock and XY gates; level-2 steps (AFM mode, Z approach) always wait for your *Execute next step*
click -- the sequence waits and goes on by itself after it. A stopped step stops the sequence.

This table is read by the copilot (copilot_agent/sequence.py) and by the language model that turns plain speech
into these commands. Edit names, aliases and texts freely. The **skill** column must be one of the skills the
code knows: stop_scan, start_scan, zoom, survey, tip_tune, tip_check, co_pick, level_check, afm_mode, to_stm,
auto_z, bias, current, hyperjump, new_site, afm_here, continue_plan. Rows with an unknown skill are ignored (and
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
| bias | set bias, sample bias | bias | value with unit: 80 mV, 0.1 V | set the STM bias, with the guards below | at once | STM mode |
| current | set current, setpoint, current setpoint | current | value with unit: 10 pA, 0.02 nA | set the STM current setpoint, with the guards below | at once | STM mode |
| hyperjump | hyper jump, hj, jump, coarse jump, new area | hyperjump | - | retract, coarse move to a fresh site, re-approach, new site | the hyperjump plan has finished (new site set) | Allow XY coarse motion (the sequence waits for it) |
| newsite | new site | new_site | - | mark a new site (coarse move done by hand): clear the map memory | at once | - |
| afmhere | afm here, stay afm | afm_here | - | AFM windows over the features of the current frame (stays here) | the AFM plan has finished | AFM mode (CO tip) |
| continue | continue search, continue plan, search, resume search | continue_plan | - | hand back to the goal plan (next playbook step) -- ends the sequence | at once (the goal plan carries on) | - |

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

Also always: bias / setpoint changes only in STM -- in constant-height AFM they are refused, `stm` first
(AFM-mode safety rule, 2026-12-14).

## Planned (not yet a command)

- **sts** at a feature / location: tip to the target, previous bias / setpoint adjustments, STS-GVP (dI/dV), back.
