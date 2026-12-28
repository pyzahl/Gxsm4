# GXSM4 manual (skeleton)

LuaLaTeX book in the same style as the Local Microscope Copilot manual
(`pyremote-tools/local_microscope_copilot/docs/manual`): IBM Plex fonts, teal accent, tip/note/caution boxes,
`\gui{}` labels exactly as GXSM4 shows them, one `ch_*.tex` per chapter.

Build: `make` (needs TeX Live with LuaLaTeX, plex-otf, fontawesome5, tcolorbox). Build out of tree to keep the
repo clean, e.g. `latexmk -lualatex -outdir=/tmp/gxsm4man gxsm4_manual.tex`.

Status (2026-12-24): written -- preface (original Gxsm history, continued), ch_intro, ch_install, ch_start
(main window, channels, Channel Selector, data sources), ch_math, ch_architecture (layers, plug-ins, HwI,
scan data flow, new HwI), ch_scan, ch_probe, ch_views, ch_data, ch_pyremote, ch_hardware (RPSPMC in detail, SR, simulator). The other chapters still hold `planned`
boxes ("To be written"); replace a box when the section is written.

Keep up to date:
- Dependencies are listed in four places: the top-level README.md, debian/control (+ control_ubuntu*),
  meson.build (+ plug-ins/*/meson.build) and ch_install.tex. Change them together; ch_install.tex carries the
  date of the last check (Debian testing + the PPA ppa:totto/gxsm).
- The preface is a running history: add a new entry at the end for each major step (same form as the others).
- ch_hardware.tex sec:coarse follows CreatecHVC/createc_hvc.py and rpspmc_gvpmover.cpp; recheck the warning about
  the RPSPMC Auto Control buttons when the mover changes.
- ch_hardware.tex sec:coarse:timing compares the approach cycle with the DSP (MK3 FB_spm_autoapproach.c) and with
  the copilot (microscope_gradio_approach.py); recheck it when either changes.
- Open points in the coarse motion code (2026-12-26, notes only, code not changed). The manual warns about them;
  remove the warning when one is solved:
  - rpspmc_gvpmover.cpp, Z arrows: `CmdAction` sets `MOV_axis = 3` for ZM and ZP, but
    `wave_out_channel_xyz[6][3]` has the axis index 0..2. `[wave][3]` is `[wave+1][0]`, the X column of the next wave
    (for the sixth wave it is outside the array). Z should be 2. Before changing it, check the default
    `[0][2] = 3`: the Z arrows then drive the GVP Z component.
  - rpspmc_gvpmover.cpp, `besocke_func`: the direction is applied twice (sign of `amp` from `MOV_pointing`, and
    `MOV_angle` 0/180, +90/-90), which cancels: X+ = X-, Y+ = Y-. Wave 1 is always 0 and wave 2 has no xy part,
    because `y[0]` is only set for channel 0. The z part jumps from -R to +R at the end of the first ramp. Z+ and Z-
    (angle +-200, clipped to 0 and -180) give the X signal.
  - rpspmc_gvpmover.cpp, `create_waveform`: a wave mapped to 0 gets `chi[j] = 0`, which is the X component. Only
    sawtooth is not affected.
  - rpspmc_gvpmover.cpp, Auto tab: no auto approach is implemented; start and cancel repeat the last move. The
    buttons may be removed in favour of Python scripts.
  - createc_hvc.py, gains: fixed 12/12/24 is sent at startup, no readback. It is not known if the THV5 can report
    its gains.
  - createc_hvc.py, square button: stop is sent with a0=X. Probably stops any axis; not tested for Y and Z.
- ch_probe.tex sec:gvp:vx (conditional jumps) follows RPSPMC rtl/gvp.v, rpspmc/src/spmc.cpp (VAL = volts, 5 V = full
  scale) and rpspmc_signals.cpp (scales); sec:gvp:ex:scan follows write_spm_scan_vector_program.
- Open points in the GVP vector extension (2026-12-26; fixes of 12-26/27 marked):
  - Full list, with PCJR = 0 checked at all levels: GVP_FINDINGS.md.
  - Fixed and tested on the FPGA development system (GXSM4 9aadc24, RPSPMC 5461db3): full speed sampling (FS), digital
    pulses, and the stale compare result in gvp.v. The reset row is only needed for older FPGA builds.
  - Sources renamed to HS-Ch-A-gpio and HS-Ch-B-RFCh (50a36f5). Figure gvp-fs-self-repeat.png still shows the old
    names. HS-Ch-B-RFCh is plotted as raw numbers with the unit V (+-32768 = +-1 V): `vp_scale_lookup` returns 1
    for it, so the scale in rpspmc_signals.cpp is not used. The factor would be SPMC_RPIN12_REFV / 32768.
  - rpspmc_hwi_eventhandling.cpp, .vpdata and probe events: the HS arrays hold up to 16 samples per point, but the
    writers go only to `current_probe_data_index`. So only the first 1/16 of an HS trace is saved, next to the
    normal times, and the HS time is not saved (seen in the code, not tested). The manual has a caution for this.
  - gvp.v: the VX test runs only between data points, so it needs at least 2 internal steps per point. The server
    gives at least 2 or 3 in normal use. With 1 step the condition is never tested (simulated).
  - gvp.v: at the end of a vector the Nrep loop is checked before `xflag`, so a condition on the loop vector does not
    leave the loop. After a jump out of a loop its counter `vec_i` is not reloaded.
  - rpspmc_control.h (`next_section`, `simulate_vector_program`, `check_GVP`): preview, duration and sum check ignore VX.
  - rpspmc_control.cpp `GVP_zero_all_smooth`: sets VP_INITIAL_SET_VEC without the component mask (bits 16-23), so
    by reading the code the server moves nothing to zero. Not tested.
- RPSPMC labels, tabs and remote ids in ch_hardware.tex follow rpspmc_control.cpp / rpspmc_pacpll.cpp; recheck
  them when the GUI changes. Screenshots in figures/live/ come from `tools/take_screenshots.py` (read-only on
  the live instance).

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
