# GXSM4 manual (skeleton)

LuaLaTeX book in the same style as the Local Microscope Copilot manual
(`pyremote-tools/local_microscope_copilot/docs/manual`): IBM Plex fonts, teal accent, tip/note/caution boxes,
`\gui{}` labels exactly as GXSM4 shows them, one `ch_*.tex` per chapter.

Build: `make` (needs TeX Live with LuaLaTeX, plex-otf, fontawesome5, tcolorbox). Build out of tree to keep the
repo clean, e.g. `latexmk -lualatex -outdir=/tmp/gxsm4man gxsm4_manual.tex`.

Status (2026-12-22): skeleton only. Every section holds a `planned` box ("To be written") with its intended
content; replace the box when the section is written.

## Plan

- Part I, Using GXSM4: intro, build/install, getting started (main window, Channel Selector), scan control,
  vector probe (GVP), views, data model and NetCDF, math, import/export, Python remote.
- Part II, Instrument and setup: hardware interfaces (RPSPMC, SR MK2/MK3, simulator/template), settings and
  GSettings, window management (X11, GNOME extension, Hyprland).
- Appendices: plug-in reference (to be generated from the `% BeginPlugInDocuSection` blocks in the plug-in
  sources, ~160 plug-ins), remote id reference (from `gxsm.list_refnames()` / `list_actions()`), troubleshooting.

## Older material to draw from (not in this repo)

- Gxsm-2 manual (SVN `Gxsm-Manual`): general, install, config, DSP design chapters.
- Gxsm-3.0 manual (SVN `Gxsm-3.0-Manual`, PDF 2019, 373 pages): program start, main window, channels,
  visualization, configuration folders, quick start, tips, DSP, plug-ins; `docuscangxsmplugins.pl` extracts the
  plug-in docs.
- Gxsm4-book (SVN `Gxsm4-book`, based on S. Schroeder's Gxsm3-book; PDF 2025, 45 pages): preface, how-tos,
  plug-in docs via `helpers/make-gxsm-manual.sh`.

## Plug-in reference (generated, 2026-12-22)

The plug-in documentation stays in the plug-in sources (`% BeginPlugInDocuSection ... % EndPlugInDocuSection`,
template: `plug-ins/docutemplate`). `tools/plugin_docs.py` extracts it into `generated/` (git-ignored) and checks it:

    make plugins      # generated/plugins.tex + generated/plugins/<category>/<name>.tex (built plug-ins only;
                      # tools/plugin_docs.py extract --all includes the others)
    make check-docs   # generated/plugin_docs_report.md: missing docs, menu path vs. plug-in struct, name vs.
                      # file / meson name, documented but not built, retired mentions, no usage, template text,
                      # invalid status / review date
    make              # both, then the PDF

Block format (backward compatible with the Gxsm-2/3 blocks):

- Header tags: `PlugInDocuCaption`, `PlugInName`, `PlugInAuthor`, `PlugInAuthorEmail` (not printed),
  `PlugInMenuPath`, and new: `PlugInStatus: current | needs-review | experimental | legacy`, `PlugInReviewed: YYYY-MM-DD`.
  Without a status an entry shows as "unreviewed".
- Body tags: `PlugInDescription`, `PlugInUsage`, `OptPlugInSection:` / `OptPlugInSubSection:` (repeatable),
  `OptPlugInSources|Objects|Dest|Config|Files|Refs|KnownBugs|Notes|Hints`. Known bugs, notes and hints are shown
  in caution / note / tip boxes. `%%` disables a tag; `% PlugInModuleIgnore` skips the block.
- Markup: LaTeX. New text should use this manual's `\gui{}`, `\cmd{}`, `\file{}` and the tip / note / caution
  environments. The old `\Gxsm...` macros still work (`plugin_macros.tex`).
- Screenshots: `\GxsmScreenShot{name}{caption}` with `figures/plugins/name.png` (or .pdf); a missing image shows
  as a small placeholder with its caption, so the build never fails on a missing figure.
