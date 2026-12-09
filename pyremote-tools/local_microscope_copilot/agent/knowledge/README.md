---
title: Knowledge base of the SPM agent
compact: false
---
# Knowledge base (shared by the local agent, the large planning model and Claude Code)

What lives where:

| File | Written by | Purpose |
|---|---|---|
| `../instructions.md` | operator | binding rules (safety, limits, output). Always in every prompt. |
| `../memory.md` | agent proposes, operator approves | learned facts and statistics, dated. Always in every prompt. |
| `knowledge/*.md` | curated (operator, Claude Code) | background know-how: practice, diagnostics, instrument, data. |
| `knowledge/procedures/*.md` | curated (operator) | procedures (e.g. co_tip.md); '## Substrate: <name>' sections are selected by `substrate:` in goal.md (local model: key points + the matching section). |
| `knowledge/samples/*.md` | curated | sample-specific facts; included when a goal lists it (`knowledge:` in goal.md front matter). Git-ignored (unpublished user projects). |
| `knowledge/proposed.md` | models (KNOWLEDGE: lines in a discussion) | candidates; the operator moves accepted ones into a topic file and deletes the rest. Git-ignored. |

Front matter of a topic file: `compact: true` means the "Key points" section goes into the local model's prompt
(small context). The large model and briefing.md always get all files in full.

Maintenance rule: one fact per bullet, with a date and a source (operator / measured / literature). Correct or delete
wrong facts instead of adding contradictions. Never put credentials, tokens, personal data or host admin notes here:
this text is sent to the online large model when that is enabled.
