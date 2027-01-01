"""copilot_agent/constants.py -- Tuning constants of the agent (operator-derived limits for AFM, approach, live ...

Moved out of microscope_gradio_agent.py (2026-12-21 restructure)."""
import os


HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # project root
DECISION_LOG = os.path.join(HERE, "gui_outputs", "agent_decisions.jsonl")
VRAM_DEV = "/sys/class/drm/card0/device"
VRAM_LIMIT_MB = 15000          # refuse a GPU run if VRAM in use + model would exceed this
MODEL_VRAM_MB = 9500           # gemma3:12b peak observed 2026-12-07: +9.4 GB
BACKENDS = ["baseline (rules, instant)", "ollama GPU (~25 s)", "ollama CPU (~5 min, GPU stays free)"]
# --------------------------------------------------------------------------------------------- plan executor (P2)
APPROACH_TARGET_PA = (50.0, 60.0)     # stop the Z approach in this current window
AFM_SPEED_DEFAULT_A_S = 15.0         # constant-height scan speed: 15 normally fine, 20 fast (operator, 2026-12-11)
AFM_SPEED_SLOW_A_S = 8.0             # very slow: helps in noisy conditions
AFM_SPEED_QUICK_A_S = 20.0           # Z-adjust and test windows (operator workflow 2026-12-12)
AFM_PIXEL_A = 0.125                  # constant-height pixel: 200 A frame -> 1600 px (operator, 2026-12-12)
AFM_STAY_MAX_RANGE_A = 256.0         # stay in the current STM frame for AFM up to this range (<= 2048 px)
AFM_BORDER_FRAC, AFM_BORDER_MIN_A = 0.10, 8.0   # final frame: whole object + a decent border on each side
AFM_ZADJ_FRAC, AFM_ZADJ_MIN_A = 0.6, 30.0       # Z-adjust SLS window: the molecule core only (slow scan = Z steps)
# contact / gap ("junction") between two units (operator 2026-12-14, scan 839 -> SLS 52 x 50 A): the final AFM window is
# centred on the contact and holds the whole contact region incl. both pores, a few A margin, neighbours left out --
# square-ish, ~50 A. Extent of the contact region before the border, clamped to this range:
AFM_JUNCTION_FRAME_A = 160.0        # STM context frame around a contact (operator: 165 A overview, neighbours visible)
AFM_JUNCTION_EXT_A = (30.0, 38.0)  # -> final window 46..54 A incl. the 8 A border
AFM_LEVEL_RAISED_NA = 0.25           # fuzzy level may go up to 0.25 nA at 1 mV (poor contrast, Z responds at 100 pA)
AFM_LEVEL_MAX_BIAS_V = 0.010         # ... only at constant-height AFM bias (1 mV, or -7 mV against the junction offset)
# AFM-mode safety (operator, 2026-12-14): in AFM (constant height: current level > 0 or bias ~1 mV) the agent changes
# back to STM (safe retract as Shift-F3) before any larger frame / range / tip move, any STM scan start, dip or coarse
# move. Inside an AFM plan, SLS windows and tip moves up to AFM_MOVE_OK_A stay in AFM (same object).
AFM_DETECT_BIAS_V = 0.02             # |bias| below this = constant-height AFM bias
AFM_MOVE_OK_A = 30.0                 # frame / tip moves up to this stay in AFM inside an AFM plan
AFM_HERE_MAX_FEATURES = 6            # 'AFM here' plan: windows over at most this many features in the frame
APPROACH_ABORT_PA = 80.0              # retract immediately above this (current-level protection is 100 pA)
APPROACH_STEP_PM = 10.0               # Z step per increment
APPROACH_MAX_PM = 300.0               # never lower Z by more than this in one approach run
# operator 2026-12-14: stop Z down when a few PEAK current readings exceed ~70 pA. The RPSPMC monitor reads low (factor
# ~2-3: 30 pA shown while gxsm showed ~80 pA; 2-5 pA at a 10 pA setpoint) -> scaled by a gain calibrated at the AFM-mode
# step (STM feedback on: real current = setpoint). Absolute floor: never below the Shift-F4 start - APPROACH_MAX_PM, also
# over repeated runs (12-14: a stopped approach was clicked again and went 300 pm deeper, the 0.1 nA limiter held it).
APPROACH_PEAK_PA, APPROACH_PEAK_N = 70.0, 3
AFM_Q_EVERY_ROWS = 25                 # live far/close/good judgement of the dF image every N new rows (pico-pilot rule)
# Auto Z by image (operator 2026-12-14: "watch only a few lines, just enough to judge, lower Z and repeat"; the 2022
# pico-pilot Z rule): far -> Z down a step, close -> back up by half the step (reversal halves it), good or a step
# below the minimum -> done. Judged on the rows since the last Z change only. Limits: AUTOZ_MAX_DOWN_A below the Z at
# switch-on, and never below the approach floor (Shift-F4 start - APPROACH_MAX_PM).
AUTOZ_STEP_A, AUTOZ_MIN_STEP_A, AUTOZ_MAX_DOWN_A = 0.3, 0.1, 1.9
# operator 2026-12-14: no good contrast while the current limit is hit -> allow more current, up to 0.3 nA (Z down
# would not help: the limiter holds Z). Limit 'hit' = Z lifted above the set height on >= this share of the judged rows.
AUTOZ_LEVEL_STEP_NA, AUTOZ_LEVEL_MAX_NA, AUTOZ_LIMIT_FRAC = 0.1, 0.3, 0.02
# AFM hold (operator 2026-12-14: "keep monitoring during AFM -- Z drift / creep; Z or the limit need fine 1 pm live
# re-adjustments for longer scans"): keep the background dF (bare substrate, features excluded) at its reference by
# 1 pm Z ref steps; limiter starting to lift -> 1 pm up. Limits: HOLD_MAX_PM in total, then stop + warn.
HOLD_EVERY_ROWS, HOLD_REF_ROWS, HOLD_STEP_PM, HOLD_MAX_STEPS = 5, 10, 1.0, 3
HOLD_DF_THR_HZ, HOLD_MAX_PM = 0.03, 50.0
I_MON_GAIN_DEFAULT, I_MON_GAIN_RANGE = 2.6, (1.0, 8.0)
# --------------------------------------------------------------------------------------------- live scan watch (P2)
LIVE_FETCH_MIN_S = 4.0          # at most one live image fetch per 4 s, and only when new lines came in
LIVE_FETCH_MIN_S_AFM = 10.0     # constant-height AFM: 3 channels per fetch, slow lines -> fewer fetches
# default channel assignment of the scan windows (operator setup): CH0 Z/Topo, CH1 Current (nA), CH2 dFrequency (Hz)
AFM_CH_CURRENT, AFM_CH_DF = 1, 2      # set B defaults only: live code uses runner.role_channel('current' / 'df')
# MUTABLE at runtime (auto Z / follow-ups raise it): read and write it as constants.AFM_CURRENT_LEVEL_PA, never
# from-import it (a from-import is a private copy). sf4 / agent AFM mode current level 0.1 nA: above it Z lifts off
# the set height
AFM_CURRENT_LEVEL_PA = 100.0
AFM_LIFT_A = 0.1                # Z above the set height by more than this = current level reached
MAP_REFRESH_AFTER_S = 45.0      # coverage map after a scan end: past the 20 s file guard and the 30 s plan continuation
CONTINUE_AFTER_S = 30.0         # after a scan ends: > the 20 s file guard in spm_goals.update(), else the new scan is not seen
PROTECT_CHOICES = ["warn only", "stop scan", "stop scan + retract to STM"]
KIND_STYLE = {"hazard": ("#ff3030", "hazard"), "chain": ("#30e0ff", "chain"), "molecule_cluster": ("#ffdc00", "cluster"),
              "island": ("#ffdc00", "island"), "dot": ("#ffffff", "dot"), "dip_mound": ("#ff9900", "mound"),
              "au_island": ("#9aa0a6", "Au island")}
# --------------------------------------------------------------------------------------------- goals and plans
METHODS = ["STM zoom", "HR-AFM (CO tip)", "STS / dI/dV", "manipulation", "other"]
