# Scenario: survey_sparse

Goal: find sparse molecules or features efficiently.

- Overview first, then patch or zoom only over detected features; avoid blind mosaics and repeats of empty areas.
- Keep the tip healthy along the way (use tip_tune_metal rules if base dF degrades).
- Allowed actions: rescan_patch, move_tip_to_candidate, no_action, ask_operator.
