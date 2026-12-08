# SPM Agent for the Microscope Copilot: Plan

Status: plan, nothing implemented yet (drafted 2026-12-07).

This document plans an agent that replaces the fixed tip-tuning escalation in
the Tip Tune Planner with context-aware decisions. Operators adjust it through
Markdown instruction and memory files and run it from the Gradio GUI. It builds
on the safety model in `project_memory.md` and the action gateway in
`llm_intent_and_action_gateway.md`. Both stay in force unchanged.

## 1. Why: what the current loop cannot do

`microscope_gradio_tip_planner.py` decides with `choose_tip_action_plan()`: a
fixed ladder keyed only on the cycle index and one autocorrelation number:

- cycles 1-2: bias pulse of 2-3 V
- from cycle 3: Z-dip of 5 Å, growing by 2 Å per cycle, at 0 V (the code
  currently caps at 9 Å; the operator's ladder goes up to 20 Å)
- **major tip clean-up** (operator, 2026-12-07): only if results stay fuzzy
  after the ladder. A full −5 V pulse plus a −15 to −25 Å dip, at most 1–2 per
  day. This is the special case where contact bias ≠ 0 V is allowed.

It does not know:

- **the tip state** as the operator judges it: base dF at the reference gap
  (100 mV / 10 pA, feedback on), measured on flat terrace. This needs a valid
  **dF zero:** with the tip retracted more than 50 Å, dF must average within
  ±0.3 Hz. If not, the PACPLL frequency reference has to be re-zeroed; for now
  the agent asks the operator to do it.
- **what earlier actions did:** this session's dips and their dF before and after
- **where it has already dipped:** every dip leaves a mound, and the clean
  "playground" gets used up
- **the goal:** a sharp metal tip, a CO tip for HR-AFM, a stable tip for STS, or
  a survey
- **the context:** sample type, how clean the area is, head temperature and drift,
  PLL lock state, vibration level

The operator weighs all of these as trade-offs, not fixed rules. The agent
should do the same.

## 2. Design principles

1. **The agent proposes; the gateway executes.** The model never calls GXSM4.
   Every proposal is a strict-JSON action that goes through the existing
   deterministic parser, unit checks, control levels, arming and confirmations.
   This is unchanged from `llm_intent_and_action_gateway.md`.
2. **One step at a time:** observe, propose one action, validate, execute,
   observe, record, then plan the next step.
3. **Adjustable without code changes.** Behaviour comes from operator-editable
   Markdown files, selected and edited in the GUI (section 4).
4. **Every decision is a training example.** Each proposal is logged together
   with the context it saw, the operator's response (approved, edited, rejected,
   with reason) and the measured outcome.
5. **The expert stays in control.** Autonomy is granted per mode and per budget,
   never by default.

## 3. Architecture

```
 GUI "Agent" tab ─────────────┐ scenario, goal, mode, approve/edit/stop
                              v
 Context builder ──> Agent core (LLM) ──> proposal JSON
   ^                                          │
   │                                          v
   │                        Deterministic gateway (existing)
   │                        units, levels, limits, budgets, confirmations
   │                                          │
   │                                          v
   │                        Controller (microscope_actions / gxsm4process)
   │                                          │
   └──── Observers <── autosaves, vpdata, event log, monitor SHM, InfluxDB
```

### 3.1 Observers: deterministic, no LLM

Most of these were prototyped during the Dec 3-4 sessions:

| Observer | Source | Output |
|---|---|---|
| Tip state | scan autosave at reference gap | base dF on flat terrace, noise, double-tip and PSF metrics |
| Tip-change detector | autosave rows | Z + dF row steps; stale rows of repeat scans are excluded (`/tmp/claude-memwatch/tipchange_watch.py`) |
| Dip map | `*.vpdata` headers + next scan | dip sites in world coordinates, imprint height, distance to features (`dipmap_plot.py`) |
| GVP result | `*.vpdata` | depth, peak current (and whether it hit the limit), dF before/after, net Z |
| PLL health | vpdata / monitor SHM | flags dF frozen at a constant value (the "unlocked" case on Dec 4) |
| dF zero check | retracted tip (>50 Å) | mean dF within ±0.3 Hz; otherwise flag "re-zero PACPLL reference" for the operator |
| Thermal | InfluxDB, `4Wire Sensor 1 Temperature` | T_head, settling estimate after a CO dose (peak about 8.2 K, tau about 9 min) |
| Landscape | existing planner analysis | hazards, flat candidates, molecules, CO sites |
| Live gauge | monitor SHM, read-only, low rate | current and dF while approaching in AFM |

These go into the prototype tools now and move into the copilot as a module
(`spm_observers.py`).

### 3.2 Context builder

The context builder produces a bounded JSON packet for each decision:

- goal and scenario name, control level, mode, remaining budget
- tip state now, plus the session's tip timeline (actions and their measured effects)
- the playground: the current frame, dip sites and imprints, free clean candidates
  with their distance to features
- environment: T_head, drift estimate, PLL status, isolator state (operator note)
- **similar past cases** from the experience dataset
  (`~/spm-copilot-experience/tip_actions.jsonl`, built by `spm_experience.py`),
  for example "12 earlier situations on Au(111) with dF about -8 Hz: 25 Å dips
  improved 9, worsened 2"
- the allowed action schema and the active safety envelope

### 3.3 Agent core

- The prompt is assembled from the instruction file, the memory file, the
  scenario file and the context packet.
- The output is a strict-JSON proposal (schema below). Prose goes only into the
  `reason` field.
- The model backend is a **mix** (operator decision, 2026-12-07):
  - **Local first:** the default, works offline. The current Ollama model is too
    weak, so a better one has to be found. This may be **several small
    task-specific local models**, loaded on demand: one for routing and chat, one
    for decisions, possibly a vision model for image checks.
  - **Large online model as fallback and verifier:** for complex cases, low local
    confidence, disagreement between models, or any high-risk proposal. One
    example is Claude via the Azure Foundry resource. Note: on 2026-12-07 that
    resource refused access with "Public access is disabled", so it needs an
    allow-listed IP or a private endpoint first.
  - The same schema and the same gateway apply to all backends; a proposal from
    the online model is not trusted more.

**Making the model SPM-specific.** Operator feedback (2026-12-07): the current
local LLM is too limited and too generic. The plan does not rely on the model
knowing SPM. The SPM knowledge goes in four layers, from most to least reliable:

1. **Deterministic observers (3.1).** All physics and measurement go here:
   dF at the reference gap, imprints, PLL lock, drift. The model receives
   numbers that are already interpreted, never raw images.
2. **Domain knowledge as text:** `instructions.md`, `memory.md`, the scenario
   files, plus retrieval over `docs/` and the session notes. This is the main
   way the model "knows" SPM, and the operator can correct it.
3. **Retrieved past cases** from the experience dataset. These are concrete
   precedents ("in similar situations X worked"), which a small model handles
   much better than abstract reasoning.
4. **Model capacity:**
   - a stronger model for the decision step, either hosted (Claude via Foundry
     once access works) or a larger local one
   - the small local model stays for chat routing
   - later, a LoRA fine-tune of a local model on the logged proposals and operator
     corrections (P4+, needs a few hundred labelled decisions first)

The scoring in section 7 makes the effect of each layer measurable, so a
backend switch is a measured decision.

Proposal schema, extending the existing online-planner schema:

```json
{
  "action": "measure_reference_dF | z_dip | bias_pulse | move_tip_to_candidate | rescan_patch | wait_thermal | switch_stm | switch_afm | no_action | ask_operator",
  "parameters": {"dip_depth_A": 7.0, "contact_bias_V": 0.0, "ramp_s": 22, "site": "candidate 3"},
  "reason": "short, specific",
  "evidence": ["tip dF -5.5 Hz at ref gap", "2 similar past cases improved"],
  "expected_observation": "base dF closer to 0 by >=0.5 Hz; imprint <3 A",
  "risk": "low|medium|high",
  "cost": {"playground_A2": 900},
  "stop_if": ["dF worse by >1 Hz", "peak current at limit and dF unchanged twice"],
  "confidence": 0.0
}
```

### 3.4 Gateway additions

The existing gateway gains agent-specific limits, all in
`microscope_controller_config.json`, none hard-coded:

- **Budgets:** maximum actions per session and per hour, maximum dips per area,
  maximum total dip depth, minimum spacing to earlier dip sites (default 50 Å)
  and to molecules or CO (default 150 Å).
- **Escalation guard:** depth may rise by at most N Å per step unless the operator
  approves a larger jump. Regular dips are capped at 20 Å, at 0 V.
- **Major clean-up budget:** −5 V pulse plus a −15 to −25 Å dip, at most 1–2
  per day, counted across sessions. It is the only path to contact bias ≠ 0 V.
- **Precondition checks:**
  - the PLL is locked and the dF zero is valid (±0.3 Hz with the tip retracted)
  - the head is within ΔT of base
  - no scan is running for the tip move
  - the reference-gap measurement is fresh
- **Mode enforcement,** see 5.

## 4. Adjustable through Markdown files

Each folder has a fixed role:

```
agent/
  instructions.md     operator-written rules, procedures, preferences (versioned)
  memory.md           learned facts and rules of thumb; agent may PROPOSE additions,
                      operator accepts/rejects in the GUI
  scenarios/
    tip_tune_metal.md       goal: base dF better than -4 Hz on metal
    co_tip_hrafm.md         goal: CO tip, bond contrast; pickup conditions
    sts_stable_tip.md       goal: stable, featureless DOS tip
    survey_sparse.md        goal: find sparse molecules, patching, not mosaics
    statistics.md           goal: unbiased coverage, positions on lattice
  sessions/<date>.md  per-session notes the agent appends (what it tried, why, result)
```

Seed content comes from what operators have already taught (see
`project_memory.md` and these sessions):

- **Reference gap:** 100 mV / 10 pA. Tip quality: about −1 Hz exceptional, −1 to
  −4 Hz good, −8 to −10 Hz blunt.
- **Measure base dF** on flat terrace away from dip mounds, at the same gap. The
  end-of-GVP dF is not a quality value.
- **Small steps first.** 5–7 Å dips at 0 V leave mounds of about 2.5 Å, 20–30 Å
  wide. More than 20 Å improves dF about 77 % of the time, but uses up
  playground.
- **Choosing the first action** when base dF is worse than about −4 Hz and the
  images are poor:
  - **unstable tip:** bias pulse first
  - **double or multiple tip:** fine-tune dip of about 5 Å at 0 V first
  - escalate from there, guided by the past cases in the experience dataset
- **dF zero:** retracted more than 50 Å, dF must average within ±0.3 Hz,
  otherwise ask the operator to re-zero the PACPLL reference.
- **External conditions** (isolators, building vibration, weather) are complex,
  entangled and largely outside what the computer can see. When in doubt, the
  agent asks the operator instead of guessing.
- **CO pickup** happens by itself on a good tip at 10 pA / 100 mV after a fresh
  dose; it can be encouraged at 70–80 mV.
- **After a CO dose**, wait for the head to settle back to base, then 30–45 min
  for drift.
- **HR-AFM approach:** after F4, lower Z in 10–20 pm steps; watch the current at
  1 mV. A good tip shows 10–30 pA at repulsive contrast; a blunt one 100 pA or
  more. Keep a margin to the 0.1 nA limit.
- **Isolators:** the active TMC isolators can misbehave after heavy rain, because
  wet ground changes the counter mass.

## 5. Operating modes, selected in the GUI

| Mode | What runs | Level |
|---|---|---|
| **Shadow** | agent proposes silently; operator works normally; proposals are compared with what the operator actually did | 0 |
| **Advisor** | proposal card with reasons and similar cases; operator acts manually or clicks "use" | 0–1 |
| **Approve-each** | agent loads the action; operator approves (or edits) every execution | 1–2 |
| **Supervised loop** | agent runs within budget and stop conditions, operator present and can stop at any time | 2 |
| **Night run** | goal-driven loop with conservative budgets; any stop condition pauses and waits; later phase only | 2, after evidence |

## 6. GUI: a new "Agent" tab in `microscope_gradio_gui.py`

- A **scenario** dropdown, a **goal** text box and a **mode** selector.
- The **instruction, memory and scenario** files open in an editable viewer with
  save, version history and diff.
- The **proposal card** shows:
  - the action and parameters
  - the reason, evidence and similar past cases
  - the expected observation
  - Approve / Edit / Reject buttons, with a reason field
- **Live state:**
  - tip-state timeline (dF over actions)
  - dip map with imprints
  - temperature and drift
  - PLL and current gauge
- **Stop** button, using the existing cooperative cancel.
- **Memory suggestions:** the agent's proposed additions to `memory.md`, each to
  accept or reject.

## 7. Learning and evaluation

- **Replay first:** run the agent offline on recorded sessions (the 300 reviewed
  sessions; especially Dec 3-4 2026). The score is how often its proposal matches
  what the expert did, or what then worked.
- **Shadow mode on live sessions** before any execution mode.
- **Outcome labels:**
  - The dF before/after at the reference gap is the primary label.
  - The image metrics are secondary.
  - Operator corrections override both.
- The experience dataset gets a **per-session tip timeline**. Automated GVP
  series are collapsed to one record (known distortion, see `spm_experience.py`
  summary).

## 8. Phases

| Phase | Deliverable | Done when |
|---|---|---|
| P0 | observers as module; experience dataset with tip timelines; `agent/` files seeded | tools run on Dec 3-4 data and reproduce the hand analysis |
| P1 | Agent tab in Advisor + Shadow mode | 2 live sessions in shadow, proposals logged with operator responses |
| P2 | Approve-each for tip tuning (dips, pulses, tip moves) | 10+ approved cycles, no gateway violations, dF tracked |
| P3 | Supervised loop with budgets | reaches target dF on clean Au in ≤ N actions without manual help |
| P4 | Scenario goals beyond tip tuning: CO pickup, patching surveys, STS site selection | per-scenario acceptance defined with operator |
| P5 | Night runs | only after P3/P4 evidence and explicit operator decision |

## 9. Decisions (operator, 2026-12-07)

1. **Model backend:** a mix. Local first, with a large online model as fallback
   and verifier for complex cases. Find a better local model, possibly several
   task-specific ones loaded on demand (3.3). Still open: which context may
   leave the machine.
2. **Starting rules:** if the tip is worse than about −4 Hz and images poorly:
   pulse first if it is unstable, a ~5 Å / 0 V fine-tune if it is double, then
   escalate using the historical records (section 4). Regular dips are capped at
   20 Å; the major clean-up is limited to 1–2 per day (3.4).
3. **Contact bias ≠ 0 V:** yes, but only as the limited major clean-up (section 1).
4. **External conditions:** too entangled and mostly out of the computer's reach.
   The agent asks the operator when in doubt. Recording them in a GUI field is
   optional. A Raspberry Pi on another computer (same account) monitors floor
   vibrations. Its data is in a separate InfluxDB, which the operator will make
   accessible later. It is **kept out of the loop for a start**; it may become an
   environment input in a later phase (same pattern as the CryoBox temperature
   observer).
5. **`memory.md` edits:** agent proposals, operator approval, for a start.
   `instructions.md` stays operator-written.

Still open:

- default budgets: dips per area, spacing, maximum actions per hour
- the target dF and maximum number of actions for the P3 acceptance test
## 10. Scientific goals (operator, 2026-12-08)

Goals like "find evidence for a new bonding motif between neighbouring molecules or ribbons" need reasoning,
not only actions.
Division of work (operator's design):

| Who | Does | Files |
|---|---|---|
| operator | states the goal, discusses it, gives verdicts from images | `agent/goals/<goal>.md`, discussion log, verdicts |
| large model (Claude Opus now; online backend later) | turns goal + discussion into a playbook of simple steps with numeric pass/fail tests; revises it when the discussion shows a problem | `agent/goals/<goal>/playbook.md`, from `briefing.md` |
| deterministic code | measures (e.g. `ribbon_pairs`), keeps candidates, scores evidence per hypothesis, evaluates the playbook tests | `spm_goals.py`, `state.json`, `ledger.jsonl` |
| local model (gemma3:12b) | explains the current step, writes the notebook narrative, answers in the discussion, flags disagreements (never changes the playbook) | `notebook.md`, `discussion.md` |
| executor | runs the chosen step (zoom / AFM prep) through the gates, with confirmation | SPM Agent tab |

Loop: scan ends -> evidence update -> playbook step (pass / fail / pending) -> executor plan -> operator confirms.

Layout (generic, 2026-12-08): `agent/goals/<goal>/` with `goal.md` (operator's free text, edited in the Goal box),
`discussions/NNN-<title>.md` (several chats per goal: operator, local agent, large model), `plan.md` (YAML steps +
notes; drafted by the agents, edited and saved in the Plan box; format in `spm_goals.PLAN_FORMAT`), `refs/`
(attached images, structures, PDFs, text + `index.json`), `notebook.md`, `ledger.jsonl`, `state.json`, `history/`.
Measurement modules are optional and named by the plan (`observer: ribbon_pairs`, `scorer: pair_contact` or a
goal-local `agent/goals/<goal>/scorer_<name>.py`, which keeps project-specific scoring out of the public code); any
test the code cannot measure becomes an operator checkpoint ("Mark current step done").
First test: gemma3:12b cannot draft plans (copied the format template literally) -- plans come from the large
model (online backend when configured, or Claude Code via `briefing.md`); the local model discusses and narrates.

Large-model backends (2026-12-08): `large_model.backend` in the config. `claude-code` runs the Claude Code CLI
headless (`claude -p`, Opus, Read tool only, no saved session) under the operator's own Claude Code login --
no API key. `api` posts to an Anthropic-compatible endpoint (`base_url`, `model`, header `key_header`) with the
key from the environment or the private `~/.config/microscope-copilot/secrets.env` (chmod 600). Connection test
without lab data: `.venv/bin/python spm_goals.py --test-large`.
