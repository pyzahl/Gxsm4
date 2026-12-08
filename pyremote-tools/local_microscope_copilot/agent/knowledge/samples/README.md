# Sample-specific knowledge (local, not in git)

One file per sample or project, e.g. `samples/<sample>.md`, same format as the topic files (front matter
`title`, `compact`, a "## Key points" section). A goal includes it by listing the name in its goal.md front
matter: `knowledge: [<sample>]`. These files are git-ignored because they usually describe unpublished user
projects. They are still sent to the online large model when that is enabled -- the operator decides.
