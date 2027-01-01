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
| `../notes/olli.md` | the agent itself | own notes: lessons from jobs, model answers and discussions (KNOWLEDGE: lines). Marked new until the operator confirms (`note ok n3`) or rejects (`note wrong n3`) them. Git-ignored, never sent to the external model. (Replaces proposed.md.) |

How a model gets the right part (`spm_library.py`): files are cut at their `## ` headings, and every section has one or
more of four topics: `tip`, `co`, `afm`, `explore`. Front matter `topics: [tip]` is the default for a file; a line
`<!-- topics: co, afm -->` right under a heading changes it for that section; `none` = found only by looking it up. A
question gets whole sections of its topics, key points first. For harder questions the local model first looks over the
list of all sections, its own notes and the goal's records, and chooses what to read. So: one subject per section, a heading
that says what is inside, sections below about 3000 characters, and not too many of them.

`compact: true` still means: the "Key points" go into the plan drafts of the local model. The large model (when the operator
asks it in a discussion) and briefing.md get all files in full.

Maintenance rule: one fact per bullet, with a date and a source (operator / measured / literature). Correct or delete
wrong facts instead of adding contradictions. Never put credentials, tokens, personal data or host admin notes here:
this text is sent to the online large model when that is enabled.
