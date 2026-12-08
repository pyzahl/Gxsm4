# Scenario: tip_tune_metal

Goal: a sharp, stable metal tip for STM imaging and as the starting point for CO pickup.

- Target: base dF better than −4 Hz at the reference gap, single tip (no doubling), stable lines.
- Done when the target is met in 2 consecutive measurements, then `no_action`.
- Escalate per instructions.md. Prefer clean Au terrace far from molecules.
- Allowed actions: measure_reference_dF, bias_pulse, z_dip, move_tip_to_candidate, rescan_patch, wait_thermal, no_action, ask_operator.
