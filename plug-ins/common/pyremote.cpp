/* -*- Mode: C++; indent-tabs-mode: nil; c-basic-offset: 8 c-style: "K&R" -*- */

/* Gnome gxsm - Gnome X Scanning Microscopy
 * universal STM/AFM/SARLS/SPALEED/... controlling and
 * data analysis software
 *
 * Gxsm Plugin Name: pyremote.C
 * ========================================
 *
 * Copyright (C) 1999 The Free Software Foundation
 *
 * Authors: Percy Zahl <zahl@fkp.uni-hannover.de>
 * additional features: Andreas Klust <klust@fkp.uni-hannover.de>
 * Large segments of code were borrowewd from gwyddion's
 * (http://gwyddion.net/) pygwy. These were originally authored by
 * David Necas (Yeti), Petr Klapetek and Jan Horak
 *
 * This program is free software; you can redistribute it and/or modify
 * it under the terms of the GNU General Public License as published by
 * the Free Software Foundation; either version 2 of the License, or
 * (at your option) any later version.
 *
 * This program is distributed in the hope that it will be useful,
 * but WITHOUT ANY WARRANTY; without even the implied warranty of
 * MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
 * GNU General Public License for more details.
 *
 * You should have received a copy of the GNU General Public License
 * along with this program; if not, write to the Free Software
 * Foundation, Inc., 59 Temple Place, Suite 330, Boston, MA 02111-1307, USA.
 */

/* Please do not change the Begin/End lines of this comment section!
 * this is a LaTeX style section used for auto generation of the PlugIn Manual
 * Chapter. Add a complete PlugIn documentation inbetween the Begin/End marks!
 * All "% PlugInXXX" commentary tags are mandatory
 * All "% OptPlugInXXX" tags are optional
 * --------------------------------------------------------------------------------
% BeginPlugInDocuSection
% PlugInDocuCaption: Python remote control
% PlugInName: pyremote
% PlugInAuthor: Stefan Schr\"oder, Percy Zahl
% PlugInAuthorEmail: stefan_fkp@users.sf.net
% PlugInMenuPath: Tools/Pyremote Console
% PlugInStatus: current
% PlugInReviewed: 2026-12-24

% PlugInDescription
This plug-in embeds a Python 3 interpreter into GXSM4 and provides the \texttt{gxsm} module
for remote control and scripting: setting and reading any remote enabled entry, triggering
actions and menu functions, starting and stopping scans, loading and saving files, and
direct numpy access to live scan and probe data.

It has three parts:
\begin{itemize}
\item the \GxsmEmph{Pyremote Console}: an editor/console window to write, load, save and run
  scripts. Scripts run in their own threads, so GXSM4 stays responsive;
\item \GxsmEmph{action scripts}: Python files in \GxsmFile{\textasciitilde/.gxsm4/pyaction/}
  that are run by name from menus, key bindings or other plug-ins, plus a script library
  that other scripts can include;
\item the \GxsmEmph{PySHM} interface: a shared memory bridge for external Python processes
  (\GxsmFile{pyremote-tools/gxsm4process.py}) to call the same \texttt{gxsm} functions from
  outside of GXSM4.
\end{itemize}

% PlugInUsage
Choose \GxsmMenu{Tools/Pyremote Console} to open the console. The last used script
is loaded again when the console opens, but is not executed automatically.
Type a single command in the command line or run the whole script in the editor.
\verb+print(gxsm.help())+ lists all functions of the \texttt{gxsm} module with a short
signature and description.

A dedicated Python virtual environment is used if it exists:
\begin{alltt}
python3 -m venv ~/.gxsm4/pyaction/GxsmPythonVenv
\end{alltt}

% OptPlugInSection: Reference

The \texttt{gxsm} module provides the following functions; \verb+print(gxsm.help())+ shows them with their
argument lists. Channel numbers count from 0, while the GXSM4 GUI numbers channels from 1 (channel 1 in the
Channel Selector is \texttt{ch=0}). Most functions return $-1$ on error.

\begin{longtable}{p{0.37\linewidth}p{0.57\linewidth}} \hline
\multicolumn{2}{l}{\GxsmEmph{Entries and actions}}\\
\texttt{help()}                 & List all functions with signature and a short description.\\
\texttt{set(id, 'value')}       & Set a remote enabled entry; the value is a string and may include a unit.\\
\texttt{get(id)}                & Get the entry value as number (in the entry's unit).\\
\texttt{gets(id)}               & Get the entry text as string, including the unit.\\
\texttt{list\_refnames()}       & List all entry ids.\\
\texttt{action(id)}             & Trigger a remote enabled button, check button or remote action.\\
\texttt{list\_actions()}        & List all action ids.\\
\texttt{signal\_emit(key)}      & Activate a menu entry by its action key (see the table below).\\
\texttt{rtquery(q)}             & Real-time query to the hardware interface, \texttt{q} one of
  \texttt{X}, \texttt{Y}, \texttt{Z}, \texttt{xy}, \texttt{zxy} (position), \texttt{o} (offsets),
  \texttt{f} (frequency shift), \texttt{s} (status), \texttt{i} (current), \texttt{U} (bias); returns three values.\\
\texttt{y\_current()}           & Current line of a scan in progress.\\
\texttt{moveto\_scan\_xy(x, y)} & Move the tip to the scan coordinate x, y.\\ \hline
\multicolumn{2}{l}{\GxsmEmph{Scan control}}\\
\texttt{startscan()}, \texttt{stopscan()} & Start / stop a scan (same as the toolbar buttons).\\
\texttt{waitscan(blocking)}     & $-1$ if no scan is in progress, else the current line. With \texttt{blocking=1}
  (or no argument) it returns only when the scan has ended and blocks all other Python code until then; a loop
  with \texttt{waitscan(0)} and \texttt{time.sleep()} is better.\\
\texttt{scaninit()}, \texttt{scanupdate()}, \texttt{scanylookup()}, \texttt{scanline()} & Low level scan
  setup calls (older hardware interfaces).\\ \hline
\multicolumn{2}{l}{\GxsmEmph{Files}}\\
\texttt{save()}                 & Auto save all scan channels.\\
\texttt{autosave()}, \texttt{autoupdate()} & Auto save / update the scans; while scanning they return the current
  line and the file name(s).\\
\texttt{saveas(ch, 'file.nc')}  & Save channel ch as file.\\
\texttt{load(ch, 'file.nc')}    & Load a file into channel ch.\\
\texttt{import(ch, file)}, \texttt{export(ch, file)} & Import / export with the file format plug-ins.\\
\texttt{save\_drawing(ch, t, l, file)} & Save the channel view (time t, layer l) as png, pdf or svg.\\ \hline
\multicolumn{2}{l}{\GxsmEmph{Channels and views}}\\
\texttt{chinfo(ch)}             & Read-only channel setup as dict: mode, view, scan direction, auto save flag
  (\texttt{as}), data source (\texttt{source}: the HwI signal name, \texttt{source\_label},
  \texttt{source\_unit}, \texttt{source\_mask}), title, Z unit, file name, \dots;
  \texttt{chinfo()} or \texttt{chinfo(-1)} returns a list for all channels. Use it to find the channel of a
  signal by name instead of relying on channel numbers.\\
\texttt{chfname(ch)}            & File name of channel ch.\\
\texttt{chmodea(ch)}, \texttt{chmodex(ch)}, \texttt{chmodem(ch)} & Set the channel mode to Active, X, Math.\\
\texttt{chmoden(ch, n)}         & Set the channel mode to data source number n: the n-th signal after the five
  channel modes in the Channel Selector's Mode list, counted from 1 (the Info column shows the HwI position,
  n$-$1).\\
\texttt{chmodeno(ch)}, \texttt{chview1d(ch)}, \texttt{chview2d(ch)}, \texttt{chview3d(ch)} & Currently without
  effect (disabled because changing the view from a script thread is not safe); return 0.\\
\texttt{set\_view\_indices(ch, t, l)} & Set the displayed time and layer index.\\
\texttt{autodisplay()}          & Auto display the active channel.\\
\texttt{quick()}, \texttt{direct()}, \texttt{log()} & Set the display mode of the active channel.\\
\texttt{crop(src, dst)}         & Crop the rectangle selected in channel src into channel dst; dst becomes the active channel.\\
\texttt{unitbz()}, \texttt{unitvolt()}, \texttt{unitev()}, \texttt{units()} & SPA-LEED unit selection.\\
\texttt{list\_windows()}        & Titles of all visible GXSM4 windows (read-only).\\
\texttt{screenshot\_window(regex, file.png[, scale])} & Save a PNG of the first visible window whose title
  matches the regular expression (read-only, used for the manual). Returns 0 on success, $-1$ bad arguments,
  $-2$ no matching window, $-3$ window has no size, $-4$ empty snapshot, $-5$ rendering failed,
  $-6$ PNG not written.\\ \hline
\multicolumn{2}{l}{\GxsmEmph{Data access}}\\
\texttt{createscan(...)}, \texttt{createscanf(...)} & Create a scan from an integer / float array (see below).\\
\texttt{get\_geometry(ch)}      & [rx, ry, x0, y0, alpha].\\
\texttt{get\_differentials(ch)} & [dx, dy, dz, dl].\\
\texttt{get\_dimensions(ch)}    & [nx, ny, nv, nt].\\
\texttt{get\_instrument\_gains()} & Current instrument gain settings (piezo gains VX, \dots).\\
\texttt{get\_data\_pkt(ch,x,y,v,t)}, \texttt{put\_data\_pkt(value,ch,x,y,v,t)} & Read / write one data value, raw (not multiplied by dz).\\
\texttt{get\_slice(ch,v,t,yi,yn)} & Numpy array [line, point] of yn lines from line yi, layer v,
  time t, multiplied by dz (in the unit of the channel). \texttt{v=-1}, \texttt{t=-1}: as displayed; $-1$ on error.\\
\texttt{get\_slice\_v(ch,x,t,yi,yn)} & Numpy array [line, layer]: the same across the layers at column x.\\
\texttt{get\_probe\_event(ch, n)} & [sets, labels, units, position [x, y, ix, iy]] of the n-th probe event of the
  scan. If n is beyond the last event, returns the number of events; \texttt{n=-99} removes all events.\\
\texttt{get\_x|y|v\_lookup(ch, i)}, \texttt{set\_x|y|v\_lookup(ch, i, value)} & Index to world coordinate
  mapping of one index.\\
\texttt{set\_scan\_lookup(ch, 'X|Y|L', start, end)} & Linear lookup of a whole dimension.\\
\texttt{get\_scan\_unit(ch, dim)}, \texttt{set\_scan\_unit(ch, dim, unit, label)} & Unit and label of dimension
  X, Y, Z, L or T.\\
\texttt{get\_object(ch, n)}     & [type, x, y, \dots] of the n-th object drawn in the channel.\\
\texttt{add\_marker\_object(ch, label, grp, x, y, size)} & Place a marker or rectangle at pixel coordinates, or at
  the current tip position with label \texttt{'xy'}.\\
\texttt{marker\_getobject\_action(ch, id, action)} & \texttt{'REMOVE'}, \texttt{'REMOVE-ALL'},
  \texttt{'GET\_COORDS'} or \texttt{'SET-OFFSET'} for markers and rectangles.\\
\texttt{add\_layerinformation(text, ch)} & Add layer information text.\\
\texttt{set\_global\_share\_parameter(key, x)} & Set a global parameter shared with plug-ins.\\ \hline
\multicolumn{2}{l}{\GxsmEmph{Misc}}\\
\texttt{echo(text)}             & Print to the terminal.\\
\texttt{logev(text)}            & Write to the GXSM4 log file and log monitor.\\
\texttt{progress(text, f)}      & Progress info: $f<0$ open, $0\dots1$ progress, $f>1$ close.\\
\texttt{sleep(n)}               & Sleep $n/10$ seconds. Blocks all other Python code meanwhile; use
  \texttt{time.sleep()} instead.\\
\texttt{set\_sc\_label(id, text)} & Set the label of a script value, id \texttt{'py-sc01'} \dots{} \texttt{'py-sc20'}.\\
\texttt{da0(x)}                 & Not available.\\ \hline
\end{longtable}

% OptPlugInSubSection: The set and get commands

Every entry field built as a remote enabled (PCS) entry has a unique id. Hover the mouse over an
entry to see its id in the tooltip, or list all ids with \texttt{gxsm.list\_refnames()}.
The ids are case-sensitive.
\texttt{get()} returns the value as floating point number, \texttt{gets()} returns the text of the
entry including the unit. \texttt{set()} takes the value as string:

\begin{alltt}
print("OffsetX = ", gxsm.get("OffsetX"))
gxsm.set("OffsetX", "12.0")
print("Now OffsetX = ", gxsm.gets("OffsetX"))

for i in gxsm.list_refnames():
    print(i, " ", gxsm.get(i), " as string: ", gxsm.gets(i))
\end{alltt}

Buttons and check buttons with an action id are triggered the same way with \texttt{gxsm.action(id)}.

% OptPlugInSubSection: Creating new scans

Pyremote can create new images from scratch using \verb+createscan+ (integer data) or
\verb+createscanf+ (float data). The arguments are the channel, the number of pixels
in x, y and v (layers), the range in x and y (in \AA), a flat array that holds
nx$\cdot$ny$\cdot$nv values, and an append flag.

This example creates a new scan with a sine landscape:

\begin{alltt}
import array
import numpy

def dist(x,y):
    return ((numpy.sin((x-50)/15.0) + numpy.sin((y-50)/15.0))*100)

m = numpy.fromfunction(dist, (100,100))
p = numpy.ravel(m).tolist()

gxsm.createscanf(0, 100, 100, 1, 10000, 10000, array.array('f', p), 0)
\end{alltt}

\GxsmScreenShot{GxsmPI_pyremote01}{An autogenerated image.}

This can be used to write importers for arbitrary file formats in Python.

% OptPlugInSubSection: Math plug-ins and menu actions

Any plug-in that has a menu entry can be executed via \texttt{gxsm.signal\_emit(key)}. Several of
them open a dialog and ask for parameters. A few math plug-ins also register a remote action
that runs them with the last used (or default) parameters and no user interaction:

\begin{tabular}{ll}
\GxsmTT{diff\_PI} & Math/Filter 1D/Diff, kernel size 5+1\\
\GxsmTT{MATH\_FILTER2D\_Smooth} & Math/Filter 2D/Smooth, radius 5\\
\end{tabular}

\begin{alltt}
gxsm.logev('my logentry')
gxsm.action('diff_PI')
\end{alltt}

The action key of a menu entry is the menu section id, a dash and the menu entry, with blanks,
slashes and colons replaced by dashes, for example:

\begin{alltt}
gxsm.signal_emit("math-filter1d-section-Koehler")
\end{alltt}

The table lists the keys of the plug-ins built in a standard GXSM4 (checked 2026-12-24).

{\small
\begin{longtable}{l|l}
Menu entry & Action key (\texttt{gxsm.signal\_emit})\\
\hline\hline
\endhead
\multicolumn{2}{l}{\GxsmEmph{Math/Arithmetic}}\\
Absolute Value & \texttt{math-arithmetic-section-Absolute-Value}\\
Add X & \texttt{math-arithmetic-section-Add-X}\\
Div X & \texttt{math-arithmetic-section-Div-X}\\
Invert & \texttt{math-arithmetic-section-Invert}\\
Log & \texttt{math-arithmetic-section-Log}\\
Max & \texttt{math-arithmetic-section-Max}\\
Mul X & \texttt{math-arithmetic-section-Mul-X}\\
Sub X & \texttt{math-arithmetic-section-Sub-X}\\
Z Limiter & \texttt{math-arithmetic-section-Z-Limiter}\\
Z Rescale & \texttt{math-arithmetic-section-Z-Rescale}\\
Z Usr Rescale & \texttt{math-arithmetic-section-Z-Usr-Rescale}\\
\multicolumn{2}{l}{\GxsmEmph{Math/Background}}\\
Gamma & \texttt{math-background-section-Gamma}\\
Line Regression & \texttt{math-background-section-Line-Regression}\\
Line: 2nd order & \texttt{math-background-section-Line--2nd-order}\\
Multiply Const & \texttt{math-background-section-Multiply-Const}\\
Pass CC & \texttt{math-background-section-Pass-CC}\\
Plane 3 Points & \texttt{math-background-section-Plane-3-Points}\\
Plane max prop & \texttt{math-background-section-Plane-max-prop}\\
Plane Regression & \texttt{math-background-section-Plane-Regression}\\
Rm Line Shifts & \texttt{math-background-section-Rm-Line-Shifts}\\
Stop CC & \texttt{math-background-section-Stop-CC}\\
Sub Const & \texttt{math-background-section-Sub-Const}\\
Timescale FFT & \texttt{math-background-section-Timescale-FFT}\\
Waterlevel & \texttt{math-background-section-Waterlevel}\\
Z drift correct & \texttt{math-background-section-Z-drift-correct}\\
\multicolumn{2}{l}{\GxsmEmph{Math/Convert}}\\
make test & \texttt{math-convert-section-make-test}\\
to byte & \texttt{math-convert-section-to-byte}\\
to complex & \texttt{math-convert-section-to-complex}\\
to double & \texttt{math-convert-section-to-double}\\
to float & \texttt{math-convert-section-to-float}\\
to long & \texttt{math-convert-section-to-long}\\
to short & \texttt{math-convert-section-to-short}\\
to short fix & \texttt{math-convert-section-to-short-fix}\\
U to float & \texttt{math-convert-section-U-to-float}\\
\multicolumn{2}{l}{\GxsmEmph{Math/Filter 1D}}\\
Despike & \texttt{math-filter1d-section-Despike}\\
Diff & \texttt{math-filter1d-section-Diff}\\
FT 1d & \texttt{math-filter1d-section-FT-1d}\\
Koehler & \texttt{math-filter1d-section-Koehler}\\
Lin stat diff & \texttt{math-filter1d-section-Lin-stat-diff}\\
Repair & \texttt{math-filter1d-section-Repair}\\
t dom filter & \texttt{math-filter1d-section-t-dom-filter}\\
\multicolumn{2}{l}{\GxsmEmph{Math/Filter 2D}}\\
Curvature & \texttt{math-filter2d-section-Curvature}\\
Despike & \texttt{math-filter2d-section-Despike}\\
Edge & \texttt{math-filter2d-section-Edge}\\
FT 2D & \texttt{math-filter2d-section-FT-2D}\\
IFT 2D & \texttt{math-filter2d-section-IFT-2D}\\
Lineinterpol & \texttt{math-filter2d-section-Lineinterpol}\\
Local height & \texttt{math-filter2d-section-Local-height}\\
Normal\_Z & \texttt{math-filter2d-section-Normal\_Z}\\
Small Convol & \texttt{math-filter2d-section-Small-Convol}\\
Smooth & \texttt{math-filter2d-section-Smooth}\\
Stat Diff & \texttt{math-filter2d-section-Stat-Diff}\\
T derive & \texttt{math-filter2d-section-T-derive}\\
\multicolumn{2}{l}{\GxsmEmph{Math/Misc}}\\
Layersmooth & \texttt{math-misc-section-Layersmooth}\\
Make Volume & \texttt{math-misc-section-Make-Volume}\\
Minzlayer & \texttt{math-misc-section-Minzlayer}\\
PSD Add & \texttt{math-misc-section-PSD-Add}\\
Shape & \texttt{math-misc-section-Shape}\\
Spectrocut & \texttt{math-misc-section-Spectrocut}\\
Workfuncextract & \texttt{math-misc-section-Workfuncextract}\\
\multicolumn{2}{l}{\GxsmEmph{Math/Probe}}\\
Image Extract & \texttt{math-probe-section-Image-Extract}\\
\multicolumn{2}{l}{\GxsmEmph{Math/Statistics}}\\
Add Trail & \texttt{math-statistics-section-Add-Trail}\\
Angular Analysis & \texttt{math-statistics-section-Angular-Analysis}\\
Auto Correlation & \texttt{math-statistics-section-Auto-Correlation}\\
Average X Profile & \texttt{math-statistics-section-Average-X-Profile}\\
Cross Correlation & \texttt{math-statistics-section-Cross-Correlation}\\
feature match (OpenCV build only) & \texttt{math-statistics-section-feature-match}\\
feature recenter (OpenCV build only) & \texttt{math-statistics-section-feature-recenter}\\
Histo HOP & \texttt{math-statistics-section-Histo-HOP}\\
Histogram & \texttt{math-statistics-section-Histogram}\\
NN-distribution & \texttt{math-statistics-section-NN-distribution}\\
Polar Histogramm & \texttt{math-statistics-section-Polar-Histogramm}\\
Slope Abs & \texttt{math-statistics-section-Slope-Abs}\\
Slope Dir & \texttt{math-statistics-section-Slope-Dir}\\
SPALEED Sim. & \texttt{math-statistics-section-SPALEED-Sim.}\\
SPALEED Simkz & \texttt{math-statistics-section-SPALEED-Simkz}\\
Stepcounter & \texttt{math-statistics-section-Stepcounter}\\
Vacancy Line Analysis & \texttt{math-statistics-section-Vacancy-Line-Analysis}\\
\multicolumn{2}{l}{\GxsmEmph{Math/Transformations}}\\
Affine & \texttt{math-transformations-section-Affine}\\
Auto Align & \texttt{math-transformations-section-Auto-Align}\\
Flip Diagonal & \texttt{math-transformations-section-Flip-Diagonal}\\
Manual Drift Fix/Align & \texttt{math-transformations-section-Manual-Drift-Fix-Align}\\
Merge H & \texttt{math-transformations-section-Merge-H}\\
Merge V & \texttt{math-transformations-section-Merge-V}\\
Mirror X & \texttt{math-transformations-section-Mirror-X}\\
Mirror Y & \texttt{math-transformations-section-Mirror-Y}\\
Movie Concat & \texttt{math-transformations-section-Movie-Concat}\\
Multi Dim Transpose & \texttt{math-transformations-section-Multi-Dim-Transpose}\\
OctoCorr & \texttt{math-transformations-section-OctoCorr}\\
Quench Scan & \texttt{math-transformations-section-Quench-Scan}\\
Reverse Layers & \texttt{math-transformations-section-Reverse-Layers}\\
Rotate & \texttt{math-transformations-section-Rotate}\\
Rotate 90deg & \texttt{math-transformations-section-Rotate-90deg}\\
Scale Scan & \texttt{math-transformations-section-Scale-Scan}\\
Shear X & \texttt{math-transformations-section-Shear-X}\\
Shear Y & \texttt{math-transformations-section-Shear-Y}\\
Shift-Area & \texttt{math-transformations-section-Shift-Area}\\
Unwrap & \texttt{math-transformations-section-Unwrap}\\
Volume Transform & \texttt{math-transformations-section-Volume-Transform}\\
\hline
\multicolumn{2}{l}{\GxsmEmph{File/Import, File/Export}}\\
ASCII & \texttt{file-import-section-ASCII}, \texttt{file-export-section-ASCII}\\
Binary & \texttt{file-import-section-Binary}, \texttt{file-export-section-Binary}\\
Cube & \texttt{file-import-section-Cube}, \texttt{file-export-section-Cube}\\
G-dat & \texttt{file-import-section-G-dat}, \texttt{file-export-section-G-dat}\\
GME Dat & \texttt{file-import-section-GME-Dat}, \texttt{file-export-section-GME-Dat}\\
Nano Scope & \texttt{file-import-section-Nano-Scope}\\
Omicron Scala & \texttt{file-import-section-Omicron-Scala}\\
PNG & \texttt{file-import-section-PNG}, \texttt{file-export-section-PNG}\\
primitive auto & \texttt{file-import-section-primitive-auto}, \texttt{file-export-section-primitive-auto}\\
PsiHDF & \texttt{file-import-section-PsiHDF}, \texttt{file-export-section-PsiHDF}\\
Quicktime & \texttt{file-import-section-Quicktime}, \texttt{file-export-section-Quicktime}\\
RHK-200 & \texttt{file-import-section-RHK-200}\\
RHK SPM32 & \texttt{file-import-section-RHK-SPM32}, \texttt{file-export-section-RHK-SPM32}\\
SDF & \texttt{file-import-section-SDF}\\
SPA4-d2d & \texttt{file-import-section-SPA4-d2d}, \texttt{file-export-section-SPA4-d2d}\\
UKSOFT-LEEM & \texttt{file-import-section-UKSOFT-LEEM}, \texttt{file-export-section-UKSOFT-LEEM}\\
Vis5D & \texttt{file-import-section-Vis5D}, \texttt{file-export-section-Vis5D}\\
WIP & \texttt{file-import-section-WIP}, \texttt{file-export-section-WIP}\\
WSxM & \texttt{file-import-section-WSxM}, \texttt{file-export-section-WSxM}\\
\end{longtable}
}

% OptPlugInSubSection: Action scripts and the script library

Action scripts are Python files in \GxsmFile{\textasciitilde/.gxsm4/pyaction/}. They are run by
name: the scan view popup menu entries SF1 \dots SF12 run \GxsmFile{sf1.py} \dots
\GxsmFile{sf12.py}, and after a scan channel is auto saved the script
\GxsmFile{auto-save-chNN.py} is run if it exists, with NN the channel index counted from 00
(channel 1 in the GUI runs \GxsmFile{auto-save-ch00.py}). In a scan window, Shift-F1 \dots{} Shift-F12 run
\GxsmFile{sf1.py} \dots{} \GxsmFile{sf12.py} as well.
Use the console menu \GxsmMenu{Action Scripts} to open (and create from a template) the scan
action scripts, the VP init scripts (\GxsmFile{vp-*-initial.py}), control and data analysis
script templates, and the libraries.

The libraries \GxsmFile{gxsm4-lib-utils}, \GxsmFile{gxsm4-lib-control}, \GxsmFile{gxsm4-lib-scan},
\GxsmFile{gxsm4-lib-probe} and \GxsmFile{gxsm4-lib-analysis} are created from built-in templates
when opened for the first time. A script includes a library with a comment line
\begin{alltt}
#GXSM_USE_LIBRARY <gxsm4-lib-utils>
\end{alltt}
which is replaced by the library source before the script runs (nested includes work). This applies to scripts
run from the console, not to action scripts.
More example scripts are in the source tree in
\GxsmFile{plug-ins/common/pyremote-gxsm-lib-script-collection/}.

% OptPlugInSubSection: External Python clients (PySHM)

At startup the plug-in creates the shared memory block \GxsmFile{/gxsm4\_py\_shm\_data\_block}
(16\,MB) and a server thread that waits for a signal (SIGUSR1) from an external process.
The external process writes the method name and its pickled arguments into the block, signals
GXSM4 and reads the pickled result back. \GxsmFile{pyremote-tools/gxsm4process.py} wraps this
in the class \texttt{gxsm\_process}, which offers the same functions as the embedded
\texttt{gxsm} module, so most scripts run inside and outside of GXSM4. With the RPSPMC it also
maps the monitor block \GxsmFile{gxsm4rpspmc\_monitors} with the live values of the controller
(positions, bias, current, PAC-PLL and Z servo values), which can be read without any call into GXSM4.
The read-only functions \texttt{chinfo}, \texttt{list\_windows} and \texttt{screenshot\_window} are made for
such external clients: the manual's screenshot tool (\GxsmFile{docs/manual/tools/take\_screenshots.py}) and the
Local Microscope Copilot (Olli) use them.

\begin{caution}
GXSM4 owns the shared memory segments: external clients must not close or unlink them.
Keep calls sequential (\texttt{gxsm4process.py} serializes them with a lock file and a minimum
interval) and do not poll in bursts while an action is running.
PySHM is not started for a second instance (\texttt{gxsm4 -s}).
An external client maps the segments when it starts; after GXSM4 is restarted, restart the client too, or it
keeps reading the old, frozen data.
\end{caution}

% OptPlugInConfig
If the environment variable \GxsmFile{PYTHONPATH} is not set, GXSM4 sets it to the current
working directory (\texttt{.}), so modules there can be imported. To import your own
modules from elsewhere, set \GxsmFile{PYTHONPATH} before starting \texttt{gxsm4}.

% OptPlugInFiles
\GxsmFile{\textasciitilde/.gxsm4/pyaction/*.py}: action scripts and libraries.
\GxsmFile{\textasciitilde/.gxsm4/pyaction/GxsmPythonVenv}: optional virtual environment.

% OptPlugInKnownBugs
The error checking is basic. A script may run with wrong parameters but not deliver the
wanted results. Remember that channel counting in scripts begins with 0.

Most functions return $-1$ on error; check critical calls.

The view functions \texttt{quick}, \texttt{direct}, \texttt{log}
change the display mode, but not the corresponding menu state. \texttt{chmodeno} and the \texttt{chview*}
functions are disabled for now.

Use \texttt{time.sleep()} for waiting in scripts, not \texttt{gxsm.sleep()} or a blocking \texttt{waitscan()}:
these stop all other Python code, and Abort Script pressed meanwhile can freeze GXSM4.

% OptPlugInHints
If you write a particularly interesting remote script, please give it back
to the community.
% EndPlugInDocuSection
 * --------------------------------------------------------------------------------
 */

#include <gtk/gtk.h>
#include <gtksourceview/gtksource.h>

#include <Python.h>
#define NPY_NO_DEPRECATED_API NPY_1_7_API_VERSION
#include "numpy/arrayobject.h"
#include "numpy/ndarraytypes.h"
#include "numpy/ndarrayobject.h"
#include "numpy/arrayobject.h"

#include <sys/types.h>
#include <signal.h>

#include "glib/gstdio.h"

#include "config.h"
#include "glbvars.h"
#include "plugin.h"
#include "gnome-res.h"
#include "action_id.h"
#include "xsmtypes.h"



#include "gapp_service.h"
#include "xsm.h"
#include "unit.h"
#include "pcs.h"

#include "gxsm_app.h"
#include "gxsm_window.h"
#include "app_view.h"
#include "surface.h"

#include "pyremote.h"

#include "pyscript_templates.h"
#include "pyscript_templates_script_libs.h"

// number of script control EC's -- but must manually match schemata in .xml files!
#define NUM_SCV 20
#define DEFAULT_SLEEP_USECS 10000

// Plugin Prototypes
static void pyremote_init( void );
static void pyremote_about( void );
static void pyremote_configure( void );
static void pyremote_cleanup( void );
static void pyremote_run(GtkWidget *w, void *data);

static void PySHM_signal_handler(int signum);


 // Fill in the GxsmPlugin Description here
GxsmPlugin pyremote_pi = {
	  NULL,                   // filled in and used by Gxsm, don't touch !
	  NULL,                   // filled in and used by Gxsm, don't touch !
	  0,                      // filled in and used by Gxsm, don't touch !
	  NULL,                   // The Gxsm-App Class Ref.pointer (called "gapp" in Gxsm) is
	  // filled in here by Gxsm on Plugin load,
	  // just after init() is called !!!
	  // ----------------------------------------------------------------------
	  // Plugins Name, CodeStly is like: Name-M1S[ND]|M2S-BG|F1D|F2D|ST|TR|Misc
	  (char *)"Pyremote",
	  NULL,
	  // Description, is shown by PluginViewer (Plugin: listplugin, Tools->Plugin Details)
	  (char *)"Remote control",
	  // Author(s)
	  (char *) "Stefan Schroeder",
	  // Menupath to position where it is appended to
	  (char *)"tools-section",
	  // Menuentry
	  N_("Pyremote Console"),
	  // help text shown on menu
	  N_("Python Remote Control Console"),
	  // more info...
	  (char *)"See Manual.",
	  NULL,          // error msg, plugin may put error status msg here later
	  NULL,          // Plugin Status, managed by Gxsm, plugin may manipulate it too
	  // init-function pointer, can be "NULL",
	  // called if present at plugin load
	  pyremote_init,
	  // query-function pointer, can be "NULL",
	  // called if present after plugin init to let plugin manage it install itself
	  NULL, // query should be "NULL" for Gxsm-Math-Plugin !!!
	  // about-function, can be "NULL"
	  // can be called by "Plugin Details"
	  pyremote_about,
	  // configure-function, can be "NULL"
	  // can be called by "Plugin Details"
	  pyremote_configure,
	  // run-function, can be "NULL", if non-Zero and no query defined,
	  // it is called on menupath->"plugin"
	  pyremote_run, // run should be "NULL" for Gxsm-Math-Plugin !!!
	  // cleanup-function, can be "NULL"
	  // called if present at plugin removal
	  NULL, // direct menu entry callback1 or NULL
	  NULL, // direct menu entry callback2 or NULL

	  pyremote_cleanup
};

class py_gxsm_console;

// GXSM PY REMOTE GUI/CONSOLE CLASS
py_gxsm_console *py_gxsm_remote_console = NULL;

// Text used in Aboutbox, please update!!a
static const char *about_text = N_("Gxsm Plugin\n\n"
                                   "Python Remote Control.");

// Symbol "get_gxsm_plugin_info" is resolved by dlsym from Gxsm, used to get Plugin's info!!
GxsmPlugin *get_gxsm_plugin_info ( void ){
	pyremote_pi.description = g_strdup_printf(N_("Gxsm pyremote plugin %s"), VERSION);
	return &pyremote_pi;
}

// 5.) Start here with the plugins code, vars def., etc.... here.
// ----------------------------------------------------------------------
//
// TODO:
// More error-handling
// Cannot return int in run
// fktname editable in preferences.
// Add numeric interface (LOW)
// Add image interface (LOW)
// Add i/o possibility (LOW)

// about-Function
static void pyremote_about(void)
{
	const gchar *authors[] = { pyremote_pi.authors, NULL};
	gtk_show_about_dialog (NULL, 
			       "program-name",  pyremote_pi.name,
			       "version", VERSION,
			       "license", GTK_LICENSE_GPL_3_0,
			       "comments", about_text,
			       "authors", authors,
			       NULL
			       );
}

// configure-Function
static void pyremote_configure(void)
{
	if(pyremote_pi.app){
		pyremote_pi.app->message("Pyremote Plugin Configuration");
	}
}

typedef struct {
        PyObject *main_module;
} PyGxsmModuleInfo;

static PyGxsmModuleInfo py_gxsm_module;


typedef struct {
        gchar *cmd;
        int mode;
        PyObject *ret;
} PyRunThreadData;

void clear_run_data(PyRunThreadData* run_data) {
        run_data->cmd = NULL;
        run_data->mode = 0;
        run_data->ret = NULL;
}



class py_gxsm_console;


static GMutex g_list_mutex;

static GMutex mutex;
#define WAIT_JOIN_MAIN {gboolean tmp; do{ g_usleep (10000); g_mutex_lock (&mutex); tmp=idle_data.wait_join; g_mutex_unlock (&mutex); }while(tmp);}
#define UNSET_WAIT_JOIN_MAIN g_mutex_lock (&mutex); idle_data->wait_join=false; g_mutex_unlock (&mutex)


typedef struct {
        remote_args ra;
        const gchar *string;
        PyObject *self;
        PyObject *args;
        gint ret;
        gboolean wait_join;
        double vec[4];
        gint64 i64;
        gchar  c;
        double *arr;
        int    n;
        remote_action_cb *ra_info;
} IDLE_from_thread_data;


class py_gxsm_console : public AppBase{
public:
	py_gxsm_console (Gxsm4app *app):AppBase(app){
                script_filename = NULL;
                script_memo_active = NULL;
                gui_ready = false;

                clear_run_data( &user_script_data );
                reset_user_script_data = true;

                action_script_running = 0;
                message_list  = NULL;
                g_mutex_init (&mutex);

                closing = false;
                console_thread = NULL;
                console_thread_done = 0;
        };
	virtual ~py_gxsm_console ();

        // start the main python interpreter (console) thread
        void start_console_thread ();
        // request python console thread to terminate, interrupt a running user script,
        // keep main loop alive while waiting (scripts may wait on main loop idle jobs),
        // returns TRUE if thread terminated (or was never started) within timeout
        gboolean shutdown_python (gint timeout_ms=5000);

        virtual void AppWindowInit(const gchar *title, const gchar *sub_title=NULL);
	
        void initialize(void);
        //## PyObject* run_string(const char *cmd, int type, PyObject *g, PyObject *l);
        static PyObject* run_string(const char *cmd, int type, PyObject *g,
                PyObject *l,
                py_gxsm_console *console = NULL);
        void show_stderr(const gchar *str);
        void initialize_stderr_redirect(PyObject *d);
        // Decrement the reference to a copied __main__, to inform the
        // interpreter it can be destroyed. If clearGlobals is true,
        // we clear our provided dict. Note that this will stop any other
        // thread running Python within the interpreter!
        void destroy_environment(PyObject *d, bool clearGlobals=false);
        // Shallow copy __main__, for use running a script.
        //## void destroy_environment(PyObject *d, gboolean show_errors);
        //##PyObject* create_environment(const gchar *filename, gboolean show_errors);
        PyObject* create_environment(const gchar *filename);

        static gpointer PyRunConsoleThread(gpointer data);
        static gpointer PyRunActionScriptThread(gpointer data);

        const char* run_command(const gchar *cmd, int mode,
                                bool reset_locals, bool reset_globals,
                                bool run_as_action_script);

        
        void push_message_async (const gchar *msg){
                g_mutex_lock (&g_list_mutex);
                if (msg)
                        message_list = g_slist_prepend (message_list, g_strdup(msg));
                else
                        message_list = g_slist_prepend (message_list, NULL); // push self terminate IDLE task mark
                g_mutex_unlock (&g_list_mutex);
                g_idle_add (pop_message_list_to_console, this); // keeps running and watching for async console data to display
        }

        static gboolean pop_message_list_to_console (gpointer user_data){
                py_gxsm_console *pygc = (py_gxsm_console*) user_data;

                g_mutex_lock (&g_list_mutex);
                if (!pygc->message_list){
                        g_mutex_unlock (&g_list_mutex);
                        return G_SOURCE_REMOVE;
                }
                GSList* last = g_slist_last (pygc->message_list);
                if (!last){
                        g_mutex_unlock (&g_list_mutex);
                        return G_SOURCE_REMOVE;
                }
                if (last -> data)  {
                        pygc->append (last -> data);
                        g_free (last -> data);
                        pygc->message_list = g_slist_delete_link (pygc->message_list, last);
                        g_mutex_unlock (&g_list_mutex);
                        return G_SOURCE_REMOVE;
                } else { // NULL data mark found
                        pygc->message_list = g_slist_delete_link (pygc->message_list, last);
                        g_mutex_unlock (&g_list_mutex);
                        pygc->append ("--END IDLE--");
                        return G_SOURCE_REMOVE; // finish IDLE task
                }
        }

        void append (const gchar *msg);

        gchar *pre_parse_script (const gchar *script, int *n_lines=NULL, int r=0); // parse script for gxsm lib include statements
        void py_gxsm_console::set_check_load_scriptfile ();

        static void open_file_callback_exec (GtkDialog *dialog,  int response, gpointer user_data);
        static void open_file_callback (GSimpleAction *action, GVariant *parameter, gpointer user_data);
        static void open_action_script_callback (GSimpleAction *action, GVariant *parameter, gpointer user_data);
        static void save_file_callback (GSimpleAction *action, GVariant *parameter, gpointer user_data);
        static void save_file_as_callback_exec (GtkDialog *dialog,  int response, gpointer user_data);
        static void save_file_as_callback (GSimpleAction *action, GVariant *parameter, gpointer user_data);
        static void configure_callback (GSimpleAction *action, GVariant *parameter, gpointer user_data);
        static void restart_interpreter_callback (GSimpleAction *action, GVariant *parameter, gpointer user_data);

        static int callback_toolbar_script (GtkWidget *widget, py_gxsm_console *self);
        static void callback_set_toolbar_script(GtkGestureClick *gesture, int n_press, double x, double y, py_gxsm_console *self);

        static void run_file (GtkButton *btn, gpointer user_data);
        static void kill (GtkToggleButton *btn, gpointer user_data);

        void create_gui(void);
        static gboolean preset_panes (gpointer user_data);

        void run(gchar *info=NULL);

        static void command_execute(GtkEntry *entry, gpointer user_data);
        static void clear_output(GtkButton *btn, gpointer user_data);
        // static gboolean check_func(PyObject *m, gchar *name, gchar *filename);


        gchar *get_gxsm_script (const gchar *name){
                gchar *tmp_script = NULL;
                gchar* path = g_strconcat (g_get_home_dir (), "/.gxsm4/pyaction", NULL);
                gchar* tmp_script_filename = g_strconcat (path, "/", name, ".py", NULL);
                g_free (path);
                if (g_file_test (tmp_script_filename, G_FILE_TEST_EXISTS)){
                        GError *err = NULL;
                        if (!g_file_get_contents(tmp_script_filename,
                                                 &tmp_script,
                                                 NULL,
                                                 &err)) {
                                gchar *message = g_strdup_printf("Cannot read content of file "
                                                                 "'%s': %s",
                                                                 tmp_script_filename,
                                                                 err->message);
                                append (message);
                                main_get_gapp()->warning (message);
                                g_free(message);
                        }
                } else {
                        gchar *message = g_strdup_printf("Action script/library %s not yet defined.\nPlease define action script using the python console.", tmp_script_filename);
                        PI_DEBUG_GP (DBG_L1, "%s", message);
                        if (strncmp (name, "auto-save-ch", 12)){ // do not pop up window for not defined aust-save-chNN.pu scripts, silently ignore
                                append(message);
                                main_get_gapp()->warning (message);
                        }
                        g_free(message);
                }
                g_free (tmp_script_filename);
                return tmp_script;
        };
        
        void run_action_script (const gchar *name){
                gchar *tmp_script = get_gxsm_script (name);
                if (tmp_script){
                        gchar *tmp = g_strdup_printf ("%s #jobs[%d]+1", N_("\n>>> Executing action script: "), action_script_running);
                        append (tmp);
                        g_free (tmp);
                        append (name);
                        append ("\n");
                        action_script_running++;
                        const gchar *output = run_command(tmp_script, Py_file_input,
                                                          false, false, true);
                        --action_script_running;
                        g_free (tmp_script);
                        append (output);
                        append (N_("\n<<< Action script finished: "));
                        append (name);
                        append ("\n");
                }
        };
        
        void set_script_filename (const gchar *name = NULL){
                if (name){
                        if (script_filename)
                                g_free (script_filename);
                        if (strstr (name, ".py")){
                                script_filename = g_strdup (name);
                        } else {
                                gchar* path = g_strconcat (g_get_home_dir (), "/.gxsm4/pyaction", NULL);
                                // attempt to create folder if not exiting
                                if (!g_file_test (path, G_FILE_TEST_IS_DIR)){
                                        PI_DEBUG_GP (DBG_L1, "creating action script folder %s", path);
                                        g_mkdir_with_parents (path, 0777);
                                }
                                script_filename = g_strconcat (path, "/", name, ".py", NULL);
                                g_free (path);
                                if (!g_file_test (script_filename, G_FILE_TEST_EXISTS)){
                                        if (strstr (script_filename, "gxsm4-script")){
                                                // make sample
                                                std::ofstream example_file;
                                                example_file.open(script_filename);
                                                example_file << "# Example python gxsm4 script file " << script_filename << " was created.\n"
                                                        "# this is the gxsm developer test and work script - see the Gxsm4 manual for more information\n";
                                                example_file << template_demo_script;
                                                example_file.close();
                                        } else if (strstr (script_filename, "gxsm4-help")){
                                                // make sample
                                                std::ofstream example_file;
                                                example_file.open(script_filename);
                                                example_file << "# Gxsm Python Script file " << script_filename << " was created.\n";
                                                example_file << template_help;
                                                example_file.close();
                                        } else if (strstr (script_filename, "gxsm4-data-access-template")){
                                                // make sample
                                                std::ofstream example_file;
                                                example_file.open(script_filename);
                                                example_file << "# Gxsm Python Script file " << script_filename << " was created.\n";
                                                example_file << template_data_access;
                                                example_file.close();
                                        } else if (strstr (script_filename, "gxsm4-control-watchdog")){
                                                // make sample
                                                std::ofstream example_file;
                                                example_file.open(script_filename);
                                                example_file << "# Gxsm Python Script file " << script_filename << " was created.\n";
                                                example_file << template_watchdog;
                                                example_file.close();
                                        } else if (strstr (script_filename, "gxsm4-control-gxsm-sok-server")){
                                                // make sample
                                                std::ofstream example_file;
                                                example_file.open(script_filename);
                                                example_file << "# Gxsm Python Script file " << script_filename << " was created.\n";
                                                example_file << template_gxsm_sok_server;
                                                example_file.close();
                                        } else if (strstr (script_filename, "gxsm4-control-thv5-autoapp")){
                                                // make sample
                                                std::ofstream example_file;
                                                example_file.open(script_filename);
                                                example_file << "# Gxsm Python Script file " << script_filename << " was created.\n";
                                                example_file << template_thv5_autoapp_script;
                                                example_file.close();
                                        } else if (strstr (script_filename, "gxsm4-control-gvp-manage")){
                                                // make sample
                                                std::ofstream example_file;
                                                example_file.open(script_filename);
                                                example_file << "# Gxsm Python Script file " << script_filename << " was created.\n";
                                                example_file << template_gvp_save_restore_script;
                                                example_file.close();
                                        } else if (g_str_has_suffix (script_filename, "/sf9.py")){
                                                // make default: GVP offset removal
                                                std::ofstream example_file;
                                                example_file.open(script_filename);
                                                example_file << "# Gxsm Python Script file " << script_filename << " was created.\n";
                                                example_file << template_gvp_default_script;
                                                example_file.close();
                                        } else if (strstr (script_filename, "gxsm4-data-cfextract-simple")){
                                                // make sample
                                                std::ofstream example_file;
                                                example_file.open(script_filename);
                                                example_file << "# Gxsm Python Script file " << script_filename << " was created.\n";
                                                example_file << template_data_cfextract_simple;
                                                example_file.close();
                                        } else if (strstr (script_filename, "gxsm4-data-cfextract-data")){
                                                // make sample
                                                std::ofstream example_file;
                                                example_file.open(script_filename);
                                                example_file << "# Gxsm Python Script file " << script_filename << " was created.\n";
                                                example_file << template_data_cfextract_data;
                                                example_file.close();
                                        } else if (strstr (script_filename, "gxsm4-3d-animate")){
                                                // make sample
                                                std::ofstream example_file;
                                                example_file.open(script_filename);
                                                example_file << "# Gxsm Python Surface3D/GL Animation Example script file " << script_filename << " was created.\n\n";
                                                example_file << template_animate;
                                                example_file.close();
                                        } else if (strstr (script_filename, "gxsm4-movie-export")){
                                                // make sample
                                                std::ofstream example_file;
                                                example_file.open(script_filename);
                                                example_file << "# Gxsm Python Script for Multi layer/time series Drawing Export " << script_filename << " was created.\n\n";
                                                example_file << template_movie_drawing_export;
                                                example_file.close();
                                        } else if (strstr (script_filename, "gxsm4-lib-utils")){
                                                // make sample
                                                std::ofstream example_file;
                                                example_file.open(script_filename);
                                                example_file << "# Gxsm Python Script Library: " << script_filename << " was created.\n\n";
                                                example_file << template_library_utils;
                                                example_file.close();
                                        } else if (strstr (script_filename, "gxsm4-lib-control")){
                                                // make sample
                                                std::ofstream example_file;
                                                example_file.open(script_filename);
                                                example_file << "# Gxsm Python Script Library: " << script_filename << " was created.\n\n";
                                                example_file << template_library_control;
                                                example_file.close();
                                        } else if (strstr (script_filename, "gxsm4-lib-scan")){
                                                // make sample
                                                std::ofstream example_file;
                                                example_file.open(script_filename);
                                                example_file << "# Gxsm Python Script Library: " << script_filename << " was created.\n\n";
                                                example_file << template_library_scan;
                                                example_file.close();
                                        } else if (strstr (script_filename, "gxsm4-lib-probe")){
                                                // make sample
                                                std::ofstream example_file;
                                                example_file.open(script_filename);
                                                example_file << "# Gxsm Python Script Library: " << script_filename << " was created.\n\n";
                                                example_file << template_library_probe;
                                                example_file.close();
                                        } else if (strstr (script_filename, "gxsm4-lib-analysis")){
                                                // make sample
                                                std::ofstream example_file;
                                                example_file.open(script_filename);
                                                example_file << "# Gxsm Python Script Library: " << script_filename << " was created.\n\n";
                                                example_file << template_library_analysis;
                                                example_file.close();
                                        } else {
                                                // make sample
                                                std::ofstream example_file;
                                                example_file.open(script_filename);
                                                example_file << "# Example python action script file " << script_filename << " was created.\n"
                                                        "# - see the Gxsm4 manual for more information\n"
                                                        "gxsm.set (\"dsp-fbs-bias\",\"0.1\") # set Bias to 0.1V\n"
                                                        "gxsm.set (\"dsp-fbs-mx0-current-set\",\"0.01\") # Set Current Setpoint to 0.01nA\n"
                                                        "# gxsm.sleep (2)  # sleep for 2/10s\n";
                                                example_file.close();
                                        }
                                }
                        }
                }
                if (script_filename){
                        SetTitle (pyremote_pi.help, script_filename);
                        g_settings_set_string (gsettings, "last-script-filename", script_filename);
                } else
                        SetTitle (pyremote_pi.help, "no valid file name");
        };
        void write_example_file (void);

        void fix_eols_to_unix (gchar *text);


        gboolean set_sc_label (const gchar *id, const gchar *l){
                // *id = g_strdup_printf ("py-sc%02d",i+1);
                if (strlen(id) < 7) return false;
                int i = atoi(&id[5]);
                if (i>0 && i <= NUM_SCV){
                        gtk_label_set_text (GTK_LABEL(sc_label[i-1]) ,l);
                        return true;
                } else return false;
        };

private:

        // Data linked to Python scripts
        PyRunThreadData user_script_data;
        bool reset_user_script_data;
        bool restart_interpreter;
        //PyRunThreadData run_data;

        gint closing; // Indicates Python console closing (atomic access)
        GThread *console_thread; // python console thread, NULL if not started (i.e. new instance mode -s)
        gint console_thread_done; // set by console thread when finished (atomic access)

        GSList *message_list;
        gboolean gui_ready;
        //##gint user_script_running;
        gint action_script_running;
        
        GSettings *gsettings;
        GtkWidget *file_menu;

        //PyGxsmModuleInfo py_gxsm_module;
        const char *example_filename = "gxsm_pyremote_example.py";

        // Console GUI elemets
        PyObject *std_err;
        PyObject *dictionary;
        GtkWidget *console_output;
        GtkTextMark *console_mark_end;
        GtkWidget *console_file_content;
        gchar *script_filename;
        gboolean query_filename;
        gboolean fail;
        gdouble exec_value;
        gdouble sc_value[NUM_SCV];
protected:
	GtkWidget *vpaned, *hpaned_scpane, *scec;
        GtkWidget *sc_label[NUM_SCV];
        GtkWidget *script_memo_active;
};



///////////////////////////////////////////////////////////////
// BLOCK I -- generic, help, get/set data, actions
///////////////////////////////////////////////////////////////

/* stolen from app_remote.C */
static void Check_ec(Gtk_EntryControl* ec, remote_args* ra){
	ec->CheckRemoteCmd (ra); // only reading PCS is thread safe!
};

static void Check_conf(GnomeResPreferences* grp, remote_args* ra){
        if (grp && ra)
                gnome_res_check_remote_command (grp, ra);
};

static void CbAction_ra(remote_action_cb* ra, gpointer* arglist){
	if(((gchar**)arglist)[1])
                if (ra->check (arglist)){
                        arglist[3] = ra; // return action entry
                        ra->print ();
                }
};

static PyObject* remote_help(PyObject *self, PyObject *args);

/* This function will build and return a python tuple
   that contains all the objects (string name) that
   you can 'set' and 'get'.

   Example output of 'print gxsm.list()':

   ('Counter', 'VOffsetZ', 'VRangeZ', 'Rotation',
   'TimeSelect', 'Time', 'LayerSelect', 'Layers',
   'OffsetY', 'OffsetX', 'PointsY', 'PointsX',
   'StepsY', 'StepsX', 'RangeY', 'RangeX')

   when no hardware is attached.

*/
static PyObject* remote_listr(PyObject *self, PyObject *args)
{
	int slen = g_slist_length( main_get_gapp()->RemoteEntryList ); // How many entries?

	// This will be our return object with as many slots as input list has:
	PyObject *ret = PyTuple_New(slen);
	GSList* tmp = main_get_gapp()->RemoteEntryList;
	for (int n=0; n<slen; n++){
                Gtk_EntryControl* ec = (Gtk_EntryControl*)tmp->data; // Look at data item in GSList.
                PyTuple_SetItem(ret, n, PyUnicode_FromString(ec->get_refname())); // Add Refname to Return-list
                tmp = g_slist_next(tmp);
        }

	return ret;
}

static PyObject* remote_lista(PyObject *self, PyObject *args)
{
	int slen = g_slist_length( main_get_gapp()->RemoteActionList ); // How many entries?

	// This will be our return object with as many slots as input list has:
	PyObject *ret = PyTuple_New(slen);
	GSList* tmp = main_get_gapp()->RemoteActionList;
	for (int n=0; n<slen; n++){
                remote_action_cb* ra = (remote_action_cb*)tmp->data; // Look at data item in GSList.
                PyTuple_SetItem(ret, n, PyUnicode_FromString(ra->get_cmd ())); // Add Refname to Return-list
                tmp = g_slist_next(tmp);
        }

	return ret;
}

static PyObject* remote_gets(PyObject *self, PyObject *args)
{
	PI_DEBUG(DBG_L2, "pyremote: Getting as string ");
	gchar *parameter;

        if (!PyTuple_Check(args))
                g_warning ("gets: PyTuple_Check failed");
        else
                PI_DEBUG_GP (DBG_L1, "gets: PyTuple_Check OK");

        
	if (!PyArg_ParseTuple(args, "s", &parameter))
		return Py_BuildValue("i", -1);

	int parameterlen = strlen(parameter);
	int slen = g_slist_length( main_get_gapp()->RemoteEntryList );

	gchar *ret = NULL;
        
	GSList* tmp = main_get_gapp()->RemoteEntryList;
	for (int n=0; n<slen; n++) {
                Gtk_EntryControl* ec = (Gtk_EntryControl*)tmp->data;

                if (strncmp(parameter, ec->get_refname(), parameterlen) == 0)
                        {
                                ret = g_strdup(ec->Get_UsrString());
                        }
                tmp = g_slist_next(tmp);
        }

	if (ret == NULL){ // If the parameter doesn't exist.
                ret = g_strdup("ERROR");
        }

	return Py_BuildValue("s", ret);
}


// Getting value in current user unit as plain double number -- could also/option get as string with unit
static PyObject* remote_get(PyObject *self, PyObject *args)
{
	PI_DEBUG(DBG_L2, "pyremote: Getting ");
	gchar *parameter;

	if (!PyArg_ParseTuple(args, "s", &parameter)){
                PyErr_Print();

                if (!PyTuple_Check(args))
                        g_warning ("get: PyTuple_Check failed");
                else
                        PI_DEBUG_GP (DBG_L1, "get: PyTuple_Check OK");
                
                PyObject *pstr = PyObject_Str(args);
                if (pstr != NULL) {
                        const char *cstr = PyUnicode_AsUTF8(pstr);
                        if (cstr != NULL) {
                                PI_DEBUG_GP (DBG_L1, "Object representation: %s", cstr);
                        }
                        Py_DECREF(pstr);
                }

                PI_DEBUG_GP (DBG_L1, "Py_Type: %s", Py_TYPE(args)->tp_name);
                PyObject *prepr = PyObject_Repr(args); // new ref
                if (prepr){
                        const char *crepr = PyUnicode_AsUTF8(prepr);
                        PI_DEBUG_GP (DBG_L1, "ObjRepr: %s", crepr ? crepr : "?");
                        Py_DECREF(prepr);
                }

                return Py_BuildValue("i", -1);
        }
        
	PI_DEBUG(DBG_L2, parameter << " query" );

	gchar *list[] = {(gchar *)"get", parameter, NULL};
	remote_args ra;
	ra.arglist = list;
	ra.qvalue  = -1e999;
	ra.qstr    = NULL;

	g_slist_foreach(main_get_gapp()->RemoteEntryList, (GFunc) Check_ec, (gpointer)&ra);
	PI_DEBUG(DBG_L2, parameter << " query result: " << ra.qvalue );

        if (ra.qstr)
                return Py_BuildValue("s", ra.qstr);
        else
                return Py_BuildValue("f", ra.qvalue);
}

static gboolean main_context_set_entry_from_thread (gpointer user_data){
        IDLE_from_thread_data *idle_data = (IDLE_from_thread_data *) user_data;
        // NOT THREAD SAFE GUI OPERATION TRIGGER HERE
        
	PI_DEBUG_GM (DBG_L2, "pyremote: main_context_set_entry_from_thread start %s %s %s", idle_data->ra.arglist[0], idle_data->ra.arglist[1], idle_data->ra.arglist[2] );
        // check PCS entries
	g_slist_foreach (main_get_gapp()->RemoteEntryList, (GFunc) Check_ec, (gpointer)&(idle_data->ra));

        // check current active/open CONFIGURE elements
	g_slist_foreach (main_get_gapp()->RemoteConfigureList, (GFunc) Check_conf, (gpointer)&(idle_data->ra));

	PI_DEBUG_GM (DBG_L2, "pyremote: main_context_set_entry_from_thread end");
        UNSET_WAIT_JOIN_MAIN;
        
        return G_SOURCE_REMOVE;
}

static PyObject* remote_set(PyObject *self, PyObject *args)
{
	PI_DEBUG(DBG_L2, "pyremote: Setting ");
	gchar *parameter, *value;
        IDLE_from_thread_data idle_data;
 
	if (!PyArg_ParseTuple(args, "ss", &parameter, &value))
		return Py_BuildValue("i", -1);

	PI_DEBUG_GM (DBG_L2, "%s to %s", parameter, value );

	idle_data.ra.qvalue = 0.;
	gchar *list[] = { (char *)"set", parameter, value, NULL };
	idle_data.ra.arglist = list;
	idle_data.wait_join = true;

	PI_DEBUG_GM (DBG_L2, "IDLE START" );
        g_idle_add (main_context_set_entry_from_thread, (gpointer)&idle_data);
	PI_DEBUG_GM (DBG_L2, "IDLE WAIT JOIN" );
        WAIT_JOIN_MAIN;
	PI_DEBUG_GM (DBG_L2, "IDLE DONE" );

	return Py_BuildValue("i", 0);
}

static gboolean main_context_action_from_thread (gpointer user_data){
        IDLE_from_thread_data *idle_data = (IDLE_from_thread_data *) user_data;
        // NOT THREAD SAFE GUI OPERATION TRIGGER HERE
	gchar *parameter=NULL;
        gchar *value=NULL;
        idle_data->ret = -1;

	if (!PyArg_ParseTuple(idle_data->args, "s|s", &parameter, &value)){
                PI_DEBUG(DBG_L2, "pyremote Action ** idle cb: PyObjArgs invalid: gxsm.action('action_id',[optional string arg])");
                UNSET_WAIT_JOIN_MAIN;
                return G_SOURCE_REMOVE;
        }

	PI_DEBUG(DBG_L2, "pyremote Action ** idle cb: PyObjArgs: " << parameter << ", " << value );

	gpointer *list[] = {(gpointer)"action", (gpointer)parameter, (gpointer)value, NULL, NULL};
        PI_DEBUG_GP (DBG_L1, "main_context_action_from_thread with [%s %s %s NULL]", (gchar*)list[0], (gchar*)list[1], (gchar*)list[2]);
	g_slist_foreach(gapp->RemoteActionList, (GFunc) CbAction_ra, list);
        idle_data->ra_info = (remote_action_cb*)(list[3]);
        idle_data->ret = 0;

        UNSET_WAIT_JOIN_MAIN;
        if (list[3]){
                if (((remote_action_cb*)list[3]) -> data_length > 0)
                        PI_DEBUG_GP (DBG_L1, "main_context_action_from_thread res [%s %s %s %d %s]", (gchar*)list[0], (gchar*)list[1], (gchar*)list[2], ((remote_action_cb*)list[3]) -> data_length, ((remote_action_cb*)list[3]) -> return_data);
                else
                        PI_DEBUG_GP (DBG_L1, "main_context_action_from_thread res [%s %s %s %d N/A]", (gchar*)list[0], (gchar*)list[1], (gchar*)list[2], ((remote_action_cb*)list[3]) -> data_length);
        }else
                PI_DEBUG_GP (DBG_L1, "main_context_action_from_thread res [%s %s %s NULL]", (gchar*)list[0], (gchar*)list[1], (gchar*)list[2]);
        return G_SOURCE_REMOVE;
}

static PyObject* remote_action(PyObject *self, PyObject *args)
{
        PI_DEBUG(DBG_L2, "pyremote: Action ");
        IDLE_from_thread_data idle_data;
        idle_data.self = self;
        idle_data.args = args;
        idle_data.wait_join = true;
        g_idle_add (main_context_action_from_thread, (gpointer)&idle_data);
        WAIT_JOIN_MAIN;
        if ( idle_data.ra_info ){
                if ( idle_data.ra_info->data_length > 0){
                        PI_DEBUG_GP (DBG_L1, "remote_action: returned with data_length=%d ", idle_data.ra_info->data_length);
                        npy_intp dims[2];
                        dims[0] = 3; // max 5
                        dims[1] = idle_data.ra_info->data_length;
                        // data_vector[0] points into a HwI-owned (static) buffer: no OWNDATA, numpy must never free() it.
                        // "N" hands our reference to the tuple ("O" would add one and leak the array object).
                        PyObject* pyarr = PyArray_SimpleNewFromData(2, dims, NPY_DOUBLE, (void*)idle_data.ra_info->data_vector[0]);
                        return Py_BuildValue("Ns", pyarr, idle_data.ra_info->return_data); // Python code will receive the array as numpy array.
                }
                if ( idle_data.ra_info->return_data){
                        PI_DEBUG_GP (DBG_L1, "remote_action: returned with return_data string: %s ", idle_data.ra_info->return_data);
                        return Py_BuildValue("s", idle_data.ra_info->return_data); // Python code will receive the string
                }
        }
        PI_DEBUG_GP (DBG_L1, "remote_action: completed with ret=%d ", idle_data.ret);
        return Py_BuildValue("i", idle_data.ret);
}

static gboolean main_context_idle_rtquery (gpointer user_data){
        IDLE_from_thread_data *idle_data = (IDLE_from_thread_data *) user_data;
        // NOT THREAD SAFE GUI OPERATIONS

	double u,v,w;
	gint64 ret = gapp->xsm->hardware->RTQuery ( idle_data->string, u,v,w);
        idle_data->vec[0]=u;
        idle_data->vec[1]=v;
        idle_data->vec[2]=w;
        idle_data->i64=ret;
        idle_data->ret = 0;

        UNSET_WAIT_JOIN_MAIN;
        return G_SOURCE_REMOVE;
}

static gint64 idle_rtquery(const gchar *m, double &x, double &y, double &z)
{
	PI_DEBUG(DBG_L2, "IDLE RTQuery ") ;
        IDLE_from_thread_data idle_data;
        idle_data.string = m;
        idle_data.wait_join = true;
        g_idle_add (main_context_idle_rtquery, (gpointer)&idle_data);
        WAIT_JOIN_MAIN;

        x=idle_data.vec[0];
        y=idle_data.vec[1];
        z=idle_data.vec[2];
        return idle_data.i64;
}



// asks HwI via RTQuery for real time watches -- depends on HwI and it's capabilities/availabel options
/* Hardware realtime monitoring -- all optional */
/* default properties are
 * "X" -> current realtime tip position in X, inclusive rotation and offset
 * "Y" -> current realtime tip position in Y, inclusive rotation and offset
 * "Z" -> current realtime tip position in Z
 * "xy" -> X and Y
 * "zxy" -> Z, X, Y [mk2/3]
 * "o" -> Z, X, Y-Offset [mk2/3]
 * "f" -> feedback watch: f0, I, Irms as read on PanView [mk2/3]
 * "s" -> status bits [FB,SC,VP,MV,(PAC)], [DSP load], [DSP load peak]  [mk2/3]
 * "i" -> GPIO watch -- speudo real time, may be chached by GXSM: out, in, dir  [mk2/3]
 * "U" -> current bias
 */

static gboolean main_context_rtquery_from_thread (gpointer user_data){
        IDLE_from_thread_data *idle_data = (IDLE_from_thread_data *) user_data;
        // NOT THREAD SAFE GUI OPERATION TRIGGER HERE
	gchar *parameter=NULL;
        idle_data->ret = -1;

	if (!PyArg_ParseTuple(idle_data->args, "s", &parameter)){
                UNSET_WAIT_JOIN_MAIN;
                return G_SOURCE_REMOVE;
        }

	double u,v,w;
	gint64 ret = gapp->xsm->hardware->RTQuery (parameter, u,v,w);
        idle_data->c=parameter[0];
        idle_data->vec[0]=u;
        idle_data->vec[1]=v;
        idle_data->vec[2]=w;
        idle_data->i64=ret;
        idle_data->ret = 0;
        if (strncmp(parameter, "X $", 3) == 0){
                idle_data->n = (int)v;
                if (idle_data->n > 0){
                        PI_DEBUG_GP (DBG_L1, "sketchy stuff: n=%d attempting to recreate *arr.", idle_data->n);
                        memcpy (&idle_data->arr, &w, sizeof(idle_data->arr));
                }
        }
        UNSET_WAIT_JOIN_MAIN;
        return G_SOURCE_REMOVE;
}

static PyObject* remote_rtquery(PyObject *self, PyObject *args)
{
	PI_DEBUG(DBG_L2, "pyremote: RTQuery ") ;
        IDLE_from_thread_data idle_data;
        idle_data.self = self;
        idle_data.args = args;
        idle_data.wait_join = true;
        idle_data.arr = NULL;
        idle_data.n = -1;

        g_idle_add (main_context_rtquery_from_thread, (gpointer)&idle_data);
        WAIT_JOIN_MAIN;

        if (idle_data.c == 'm'){
                static char uu[10] = { 0,0,0,0, 0,0,0,0, 0,0};
                strncpy ((char*) uu, (char*)&idle_data.i64, 8);
                return Py_BuildValue("fffs", idle_data.vec[0], idle_data.vec[1], idle_data.vec[2], uu);
        } else if (idle_data.c == 'X'){
                gchar *js=NULL;

                if (!PyArg_ParseTuple(args, "s", &js))
                        return Py_BuildValue("fff",  idle_data.vec[0], idle_data.vec[1], idle_data.vec[2]);
                if (strncmp(js, "X {", 3) == 0)
                        return Py_BuildValue("fff",  idle_data.vec[0], idle_data.vec[1], idle_data.vec[2]);
                if (strncmp(js, "X *", 3) == 0)
                        return Py_BuildValue("fff",  idle_data.vec[0], idle_data.vec[1], idle_data.vec[2]);
                if (strncmp(js, "X $", 3) == 0){
                        npy_intp dims[1] = { idle_data.n };
                        if (idle_data.n > 0){
                                PyObject *signal_arr = PyArray_SimpleNewFromData(1, dims, NPY_DOUBLE, (void*)idle_data.arr);
                                return Py_BuildValue("fffN",  idle_data.vec[0], idle_data.vec[1], idle_data.vec[2], signal_arr); // N: steal ref, no leak
                        }
                }
                return Py_BuildValue("fff",  idle_data.vec[0], idle_data.vec[1], idle_data.vec[2]);
        } else
                return Py_BuildValue("fff",  idle_data.vec[0], idle_data.vec[1], idle_data.vec[2]);
}

// asks HwI via RTQuery for real time watches -- depends on HwI and it's capabilities/availabel options
static PyObject* remote_y_current(PyObject *self, PyObject *args)
{
	PI_DEBUG(DBG_L2, "pyremote: y_current ") ;
	//gchar *parameter;

	gint y = main_get_gapp()->xsm->hardware->RTQuery ();

	return Py_BuildValue("i", y);
}

static gboolean main_context_remote_moveto_scan_xy_from_thread (gpointer user_data){
        IDLE_from_thread_data *idle_data = (IDLE_from_thread_data *) user_data;
        // NOT THREAD SAFE GUI OPERATION TRIGGER HERE

        main_get_gapp()->xsm->hardware->MovetoXY
                (R2INT(main_get_gapp()->xsm->Inst->XA2Dig(main_get_gapp()->xsm->data.s.sx)),
                 R2INT(main_get_gapp()->xsm->Inst->YA2Dig(main_get_gapp()->xsm->data.s.sy)));
        
        main_get_gapp()->spm_update_all ();

        UNSET_WAIT_JOIN_MAIN;
        return G_SOURCE_REMOVE;
}

static PyObject* remote_moveto_scan_xy(PyObject *self, PyObject *args)
{
	PI_DEBUG(DBG_L2, "pyremote: Moveto Scan XY ");
	//remote_args ra;
	double x, y;
        
	if (!PyArg_ParseTuple(args, "dd", &x, &y))
		return Py_BuildValue("i", -1);

	PI_DEBUG(DBG_L2, x << ", " << y );

        if (x >= -main_get_gapp()->xsm->data.s.rx/2 && x <= main_get_gapp()->xsm->data.s.rx/2 &&
            y >= -main_get_gapp()->xsm->data.s.ry/2 && y <= main_get_gapp()->xsm->data.s.ry/2){
        
                main_get_gapp()->xsm->data.s.sx = x;
                main_get_gapp()->xsm->data.s.sy = y;

                IDLE_from_thread_data idle_data;
                idle_data.wait_join = true;
                g_idle_add (main_context_remote_moveto_scan_xy_from_thread, (gpointer)&idle_data);
                WAIT_JOIN_MAIN;
        
                return Py_BuildValue("i", 0);
        } else {
                g_warning ("PyRemote: Set Scan XY: requested position (%g, %g) Ang out of current scan range.", x,y);
                return Py_BuildValue("i", -1);
        }
}


///////////////////////////////////////////////////////////////
// BLOCK II -- scan actions
///////////////////////////////////////////////////////////////

static gboolean main_context_emit_toolbar_action_from_thread (gpointer user_data){
        IDLE_from_thread_data *idle_data = (IDLE_from_thread_data *) user_data;
        // NOT THREAD SAFE GUI OPERATION TRIGGER HERE

	PI_DEBUG_GM (DBG_L2, "pyremote: main_context_emit_toolbar_action  >%s<", idle_data->string);

        if (!strcmp (idle_data->string, "Toolbar_Scan_Start")){
                // CHECK FOR SCAN REPEAT OPTION SET, DISABLE!
                GSettings *global_settings = g_settings_new (GXSM_RES_BASE_PATH_DOT ".global");
                g_settings_set_int (global_settings, "math-global-share-variable-repeatmode-override", 1);
                g_clear_object (&global_settings);
        }


        main_get_gapp()->signal_emit_toolbar_action (idle_data->string);

        UNSET_WAIT_JOIN_MAIN;
        return G_SOURCE_REMOVE;
}

static PyObject* remote_startscan(PyObject *self, PyObject *args)
{
	PI_DEBUG_GM (DBG_L2, "pyremote: Starting scan");
        IDLE_from_thread_data idle_data;
        idle_data.string = "Toolbar_Scan_Start";
        idle_data.wait_join = true;
        g_idle_add (main_context_emit_toolbar_action_from_thread, (gpointer)&idle_data);
	PI_DEBUG_GM (DBG_L2, "pyremote: startscan idle job initiated");
        WAIT_JOIN_MAIN;
	PI_DEBUG_GM (DBG_L2, "pyremote: startscan idle job completed");
	return Py_BuildValue("i", 0);
}

static gboolean main_context_createscan_from_thread (gpointer user_data){
        IDLE_from_thread_data *idle_data = (IDLE_from_thread_data *) user_data;

        // NOT THREAD SAFE GUI OPERATION TRIGGER HERE
        long ch;
	long sizex, sizey, sizev;
	double rangex, rangey;
	PyObject *obj;
        long append=0;

        idle_data->ret = -1;
        
        sizev=1; // try xyv
	if(!PyArg_ParseTuple (idle_data->args, "llllddOl", &ch, &sizex, &sizey, &sizev, &rangex, &rangey, &obj, &append)){
                UNSET_WAIT_JOIN_MAIN;
                return G_SOURCE_REMOVE;
        }
        PI_DEBUG_GP (DBG_L1, "Create Scan: %ld x %ld [x %ld], size %g x %g Ang from python array, append=%ld",sizex, sizey, sizev, rangex, rangey, append);

        Py_buffer view;
        gboolean rf=false;
        if (PyObject_CheckBuffer (obj)){
                if (PyObject_GetBuffer (obj, &view, PyBUF_SIMPLE)){
                        UNSET_WAIT_JOIN_MAIN;
                        return G_SOURCE_REMOVE;
                }
                rf=true;
        }
        if ( (long unsigned int)(view.len / sizeof(long)) != (long unsigned int)(sizex*sizey*sizev) ){
                g_warning ("Create Scan: ERROR array len=%ld does not match nx x ny=%ld", view.len / sizeof(long), sizex*sizey);
                UNSET_WAIT_JOIN_MAIN;
                return G_SOURCE_REMOVE;
        }
        PI_DEBUG_GP (DBG_L1, "Create Scan: array len=%ld OK.", view.len / sizeof(long));
        

	//Scan *dst;
	//main_get_gapp()->xsm->ActivateFreeChannel();
	//dst = main_get_gapp()->xsm->GetActiveScan();
	Scan *dst = main_get_gapp()->xsm->GetScanChannel (ch);

        if (dst){
                PI_DEBUG_GP (DBG_L1, "Resize");
                dst->mem2d->Resize (sizex, sizey, sizev, ZD_FLOAT);

                dst->data.s.nx = sizex;
                dst->data.s.ny = sizey;
                dst->data.s.nvalues = sizev;
                dst->data.s.ntimes = 1;
                
                dst->data.s.dx = rangex/(sizex-1);
                dst->data.s.dy = rangey/(sizey-1);
                dst->data.s.dz = 1;
                dst->data.s.rx = rangex;
                dst->data.s.ry = rangey;

                dst->data.s.x0 = 0.;
                dst->data.s.y0 = 0.;
                dst->data.s.alpha = 0.;

                dst->data.ui.SetUser ("User");

                gchar *tmp=g_strconcat ("PyCreate ",
                                        NULL);
                dst->data.ui.SetComment (tmp);
                g_free (tmp);

                PI_DEBUG_GP (DBG_L1, "Convert Data");
                /*Read*/

                long *buf = (long*)view.buf;

                long stridex = sizex;
                long strideyx = stridex*sizey;
                
                for(gint v=0; v<dst->mem2d->GetNv(); v++)
                        for(gint i=0; i<dst->mem2d->GetNy(); i++)
                                for(gint j=0; j<dst->mem2d->GetNx(); j++)
                                        dst->mem2d->data->Z( (double)buf[j+stridex*i+strideyx*v], j, i, v);
                dst->data.orgmode = SCAN_ORG_CENTER;
                dst->mem2d->data->MkXLookup (-dst->data.s.rx/2., dst->data.s.rx/2.);
                dst->mem2d->data->MkYLookup (-dst->data.s.ry/2., dst->data.s.ry/2.);
                dst->mem2d->data->MkVLookup (0, dst->data.s.nvalues-1);

                if (append > 0){
                        // append in time
                        //dst->GetDataSet(data);
                        
                        double t=0., t0=0.;
                        if (!dst->TimeList) // reference to the first frame/image loaded
                                t0 = (double)dst->data.s.tStart;
                        
                        t = (double)dst->data.s.tStart - t0;
                        dst->mem2d->add_layer_information (new LayerInformation ("name", 0., "PyScanCreate"));
                        dst->mem2d->add_layer_information (new LayerInformation ("t",t, "%.2f s"));
                        dst->mem2d->data->update_ranges (0);
                        dst->append_current_to_time_elements (-1, t);
                } else
                        dst->free_time_elements ();
                
                main_get_gapp()->spm_update_all();
                dst->draw();

                if (rf)
                        PyBuffer_Release (&view);

                idle_data->ret = 0;
                UNSET_WAIT_JOIN_MAIN;
                return G_SOURCE_REMOVE;
        }

        if (rf)
                PyBuffer_Release (&view);
        
        UNSET_WAIT_JOIN_MAIN;
        return G_SOURCE_REMOVE;
}

static PyObject* remote_createscan(PyObject *self, PyObject *args)
{
	PI_DEBUG_GM (DBG_L2, "pyremote: Creating scan");
        IDLE_from_thread_data idle_data;
        idle_data.self = self;
        idle_data.args = args;
        idle_data.wait_join = true;

        g_idle_add (main_context_createscan_from_thread, (gpointer)&idle_data);
        WAIT_JOIN_MAIN;

        return Py_BuildValue("i", idle_data.ret);
}

///////////////////////////////////////////////////////////////
static gboolean main_context_createscanf_from_thread (gpointer user_data){
        IDLE_from_thread_data *idle_data = (IDLE_from_thread_data *) user_data;

        // NOT THREAD SAFE GUI OPERATION TRIGGER HERE

	PyObject *obj;

        long ch;
	long sizex, sizey, sizev;
	double rangex, rangey;
        long append=0;

        idle_data->ret = -1;

        sizev=1; // try xyv
	if(!PyArg_ParseTuple (idle_data->args, "llllddOl", &ch, &sizex, &sizey, &sizev, &rangex, &rangey, &obj, &append)){
                UNSET_WAIT_JOIN_MAIN;
                return G_SOURCE_REMOVE;
        }
        PI_DEBUG_GP (DBG_L1, "Create Scan Float: %ld x %ld [x %ld], size %g x %g Ang from python array, append=%ld",sizex, sizey, sizev, rangex, rangey, append);

        Py_buffer view;
        gboolean rf=false;

        if (PyObject_CheckBuffer (obj)){
                if (PyObject_GetBuffer (obj, &view, PyBUF_SIMPLE)){
                        UNSET_WAIT_JOIN_MAIN;
                        return G_SOURCE_REMOVE;
                }
                rf=true;
        }
	if ( (long unsigned int)(view.len / sizeof(float)) != (long unsigned int)(sizex*sizey*sizev) ) {
                g_warning ("Create Scan: ERROR array len=%ld does not match nx x ny x v = %ld", view.len / sizeof(float), sizex*sizey*sizev);
                UNSET_WAIT_JOIN_MAIN;
                return G_SOURCE_REMOVE;
	}
        PI_DEBUG_GP (DBG_L1, "Create Scan: array len=%ld OK.", view.len / sizeof(float));
        
	//if (PyObject_AsWriteBuffer(the_array, (void **) &pbuf, (Py_ssize_t*)&blen))
	//	return Py_BuildValue("i", -1);
	//Scan *dst;
	//main_get_gapp()->xsm->ActivateFreeChannel();
	//dst = main_get_gapp()->xsm->GetActiveScan();

	Scan *dst = main_get_gapp()->xsm->GetScanChannel (ch);
        if (dst){
        
                dst->mem2d->Resize (sizex, sizey, sizev, ZD_FLOAT);

                dst->data.s.nx = sizex;
                dst->data.s.ny = sizey;
                dst->data.s.nvalues = sizev;
                dst->data.s.ntimes = 1;

                dst->data.s.dx = rangex/(sizex-1);
                dst->data.s.dy = rangey/(sizey-1);
                dst->data.s.dz = 1;
                dst->data.s.rx = rangex;
                dst->data.s.ry = rangey;

                dst->data.s.x0 = 0.;
                dst->data.s.y0 = 0.;

                dst->data.ui.SetUser("User");

                gchar *tmp = g_strconcat("PyCreate ", NULL);
                dst->data.ui.SetComment(tmp);
                g_free(tmp);

                /*Read */
                float *buf = (float*)view.buf;
                long stridex = sizex;
                long strideyx = stridex*sizey;
                for(gint v=0; v<dst->mem2d->GetNv(); v++)
                        for (gint i = 0; i < dst->mem2d->GetNy(); i++)
                                for (gint j = 0; j < dst->mem2d->GetNx(); j++)
                                        dst->mem2d->data->Z(buf[j + stridex * i + strideyx * v], j, i, v);

                dst->data.orgmode = SCAN_ORG_CENTER;
                dst->mem2d->data->MkXLookup(-dst->data.s.rx / 2.,
                                            dst->data.s.rx / 2.);
                dst->mem2d->data->MkYLookup(-dst->data.s.ry / 2.,
                                            dst->data.s.ry / 2.);
                dst->mem2d->data->MkVLookup (0, dst->data.s.nvalues-1);

                if (append > 0){
                        // append in time
                        //dst->GetDataSet(data);
                        
                        double t=0., t0=0.;
                        if (!dst->TimeList) // reference to the first frame/image loaded
                                t0 = (double)dst->data.s.tStart;
                        
                        t = (double)dst->data.s.tStart - t0;
                        dst->mem2d->add_layer_information (new LayerInformation ("name", 0., "PyScanCreate"));
                        dst->mem2d->add_layer_information (new LayerInformation ("t",t, "%.2f s"));
                        dst->mem2d->data->update_ranges (0);
                        dst->append_current_to_time_elements (-1, t);
                } else
                        dst->free_time_elements ();

                main_get_gapp()->spm_update_all();
                dst->draw();
                dst = NULL;

                if (rf)
                        PyBuffer_Release (&view);

                idle_data->ret = 0;
                UNSET_WAIT_JOIN_MAIN;
                return G_SOURCE_REMOVE;
        }
        
        if (rf)
                PyBuffer_Release (&view);

        UNSET_WAIT_JOIN_MAIN;
        return G_SOURCE_REMOVE;
}


static PyObject *remote_createscanf(PyObject * self, PyObject * args)
{
	PI_DEBUG(DBG_L2, "pyremote: Creating scanf");
        IDLE_from_thread_data idle_data;
        idle_data.self = self;
        idle_data.args = args;
        idle_data.wait_join = true;

        g_idle_add (main_context_createscanf_from_thread, (gpointer)&idle_data);
        WAIT_JOIN_MAIN;

        return Py_BuildValue("i", idle_data.ret);
}

static PyObject* remote_get_scan_unit(PyObject *self, PyObject *args)
{
	PI_DEBUG(DBG_L2, "pyremote: set scan zunit ");
	//remote_args ra;
        int ch;
	gchar *udim, *unitid, *ulabel;

	if (!PyArg_ParseTuple(args, "ls", &ch, &udim))
		return Py_BuildValue("i", -1);

	Scan *dst = main_get_gapp()->xsm->GetScanChannel (ch);
        if (dst){
                UnitObj *u = NULL;
                switch (udim[0]){
                case 'x': case 'X':
                        u=dst->data.Xunit; break;
                case 'y': case 'Y':
                        u=dst->data.Yunit; break;
                case 'z': case 'Z':
                        u=dst->data.Zunit; break;
                case 'l': case 'L': case 'v': case 'V':
                        u=dst->data.Vunit; break;
                case 't': case 'T':
                        u=dst->data.TimeUnit; break;
                default:
                        g_message ("Invalid axis Id given.");
                        return Py_BuildValue("i", -1);
                }
                
                if (u){
                        g_message ("Get Scan Unit %c [%s] in %s", udim[0], u->Label(), u->Symbol());
                        return Py_BuildValue("ss", u->Label(), u->Symbol());
                } else {
                        g_message ("Internal unit error.");
                        return Py_BuildValue("i", -1);
                }
        }
        else {
                g_message ("Invalid channel %d given.", ch);
                return Py_BuildValue("is", -1, "Invalid axis");
        }
	return Py_BuildValue("is", 0, "Not an active scan data channel");
}

static PyObject* remote_set_scan_unit(PyObject *self, PyObject *args)
{
	PI_DEBUG(DBG_L2, "pyremote: set scan zunit ");
	//remote_args ra;
        int ch;
	gchar *udim, *unitid, *ulabel;

	if (!PyArg_ParseTuple(args, "lsss", &ch, &udim, &unitid, &ulabel))
		return Py_BuildValue("i", -1);

	Scan *dst = main_get_gapp()->xsm->GetScanChannel (ch);
        if (dst){
       
                UnitObj *u = main_get_gapp()->xsm->MakeUnit (unitid, ulabel);
                g_message ("Set Scan Unit %c [%s] in %s", udim[0], u->Label(), u->Symbol());
                switch (udim[0]){
                case 'x': case 'X':
                        dst->data.SetXUnit(u); break;
                case 'y': case 'Y':
                        dst->data.SetYUnit(u); break;
                case 'z': case 'Z':
                        dst->data.SetZUnit(u); break;
                case 'l': case 'L': case 'v': case 'V':
                        dst->data.SetVUnit(u); break;
                case 't': case 'T':
                        dst->data.SetTimeUnit(u); break;
                default:
                        g_message ("Invalid Dimension Id given.");
                        break;
                }
                delete u;
        }
        else {
                g_message ("Invalid channel %d given.", ch);
                return Py_BuildValue("i", -1);
        }
	return Py_BuildValue("i", 0);
}

static PyObject* remote_set_scan_lookup(PyObject *self, PyObject *args)
{
	PI_DEBUG(DBG_L2, "pyremote: set scan lookup ");
	//remote_args ra;
        int ch;
	gchar *udim;
        double start, end;

	if (!PyArg_ParseTuple(args, "lsdd", &ch, &udim, &start, &end))
		return Py_BuildValue("i", -1);

	Scan *dst = main_get_gapp()->xsm->GetScanChannel (ch);
        if (dst){
       
                switch (udim[0]){
                case 'x': case 'X':
                        dst->mem2d->data->MkXLookup(start, end); break;
                case 'y': case 'Y':
                        dst->mem2d->data->MkYLookup(start, end); break;
                case 'l': case 'L': case 'v': case 'V':
                        dst->mem2d->data->MkVLookup(start, end); break;
                default:
                        g_message ("Invalid Dimension Id given.");
                        break;
                }
        }
        else
                return Py_BuildValue("i", -1);

	return Py_BuildValue("i", 0);
}


static PyObject* remote_getgeometry(PyObject *self, PyObject *args)
{
	PI_DEBUG(DBG_L2, "pyremote:getgeometry");

	long ch;

	if (!PyArg_ParseTuple (args, "l", &ch))
		return Py_BuildValue("ddddd", 0., 0., 0., 0., 0.);

	Scan *src = main_get_gapp()->xsm->GetScanChannel (ch);
        if (src)
                return Py_BuildValue("ddddd", src->data.s.rx, src->data.s.ry, src->data.s.x0, src->data.s.y0, src->data.s.alpha);
        else
		return Py_BuildValue("ddddd", 0., 0., 0., 0., 0.);
}

static PyObject* remote_getdifferentials(PyObject *self, PyObject *args)
{
	PI_DEBUG(DBG_L2, "pyremote:getdifferentials");

	long ch;

	if (!PyArg_ParseTuple (args, "l", &ch))
		return Py_BuildValue("dddd", 0., 0., 0., 0.);

	Scan *src = main_get_gapp()->xsm->GetScanChannel (ch);
        if (src)
                return Py_BuildValue("dddd", src->data.s.dx, src->data.s.dy, src->data.s.dz, src->data.s.dl);
        else
		return Py_BuildValue("dddd", 0., 0., 0., 0.);
}

static PyObject* remote_getdimensions(PyObject *self, PyObject *args)
{
	PI_DEBUG(DBG_L2, "pyremote:getdimensions");

	long ch;

	if (!PyArg_ParseTuple (args, "l", &ch))
		return Py_BuildValue("llll", -1, -1, -1, -1);

	Scan *src = main_get_gapp()->xsm->GetScanChannel (ch);
        if (src)
                return Py_BuildValue("llll", src->mem2d->GetNx (), src->mem2d->GetNy (), src->mem2d->GetNv (), src->number_of_time_elements ());
        else
		return Py_BuildValue("llll", -1, -1, -1, -1);
}

// {"get_instrument_gains_xyz", remote_getgains_xyz, METH_VARARGS, "Get XYZ Gain Settings: [VX,VY,VZ, V2XA,V2YA,V2ZA]=gxsm.get_instrument_gains_xyz ()"},
static PyObject* remote_get_instrument_gains(PyObject *self, PyObject *args)
{
	PI_DEBUG(DBG_L2, "pyremote:get_instrument_gains_xyz");
        PyObject *Vxyz  = Py_BuildValue("[ddd]", main_get_gapp()->xsm->Inst->VX(), main_get_gapp()->xsm->Inst->VY(), main_get_gapp()->xsm->Inst->VZ());
        PyObject *AVxyz = Py_BuildValue("[ddd]", main_get_gapp()->xsm->Inst->Volt2XA(1.), main_get_gapp()->xsm->Inst->Volt2YA(1.), main_get_gapp()->xsm->Inst->Volt2ZA(1.));
        PyObject *Vxyz0 = Py_BuildValue("[ddd]", main_get_gapp()->xsm->Inst->VX0(), main_get_gapp()->xsm->Inst->VY0(), main_get_gapp()->xsm->Inst->VZ0());
        PyObject *AVxyz0= Py_BuildValue("[ddd]", main_get_gapp()->xsm->Inst->Volt2X0A(1.), main_get_gapp()->xsm->Inst->Volt2Y0A(1.), main_get_gapp()->xsm->Inst->Volt2Z0A(1.));
 
        PyObject *dict = Py_BuildValue("{s:O, s:O, s:O, s:O, s:d, s:d, s:d, s:d, s:d, s:d}",
                                       "Vxyz",    Vxyz,
                                       "AVxyz",  AVxyz,
                                       "Vxyz0",   Vxyz0,
                                       "AVxyz0", AVxyz0,
                                       "BiasGain", main_get_gapp()->xsm->Inst->BiasGainV2V(),
                                       "IVC-nAmpere2V", main_get_gapp()->xsm->Inst->nAmpere2V(1.0),
                                       "IVC-A/V", 1e9*main_get_gapp()->xsm->Inst->nAmpere2V(1.0),
                                       "nNewton2V", main_get_gapp()->xsm->Inst->nNewton2V(1.0),
                                       "dHertz2V", main_get_gapp()->xsm->Inst->dHertz2V(1.0),
                                       "eV2V", main_get_gapp()->xsm->Inst->eV2V(1.0)
                                       );
        // Decrement reference count for the earlier PyObjects as Py_BuildValue increments it
        Py_XDECREF(Vxyz);
        Py_XDECREF(AVxyz);
        Py_XDECREF(Vxyz0);
        Py_XDECREF(AVxyz0);

        return dict;
}



static PyObject* remote_getdatapkt(PyObject *self, PyObject *args)
{
	PI_DEBUG(DBG_L2, "pyremote:getdatapkt");

	long ch;
        double x, y, v, t;
        
	if (!PyArg_ParseTuple (args, "ldddd", &ch, &x, &y, &v, &t))
		return Py_BuildValue("d", 0.);

	Scan *src = main_get_gapp()->xsm->GetScanChannel (ch);
        if (src)
                if (t > 0.)
                        return Py_BuildValue("d", src->mem2d->GetDataPktInterpol (x,y,v, src, (int)(t)));
                else
                        return Py_BuildValue("d", src->mem2d->GetDataPktInterpol (x,y,v));
        else
		return Py_BuildValue("d", 0.);
}

static PyObject* remote_putdatapkt(PyObject *self, PyObject *args)
{
	PI_DEBUG(DBG_L2, "pyremote: putdatapkt");
	long ch;
        long x, y, v, t;
        double value;
        
	if (!PyArg_ParseTuple (args, "dlllll", &value, &ch, &x, &y, &v, &t))
		return Py_BuildValue("i", -1);

	Scan *dst = main_get_gapp()->xsm->GetScanChannel (ch);
        if (dst){
                dst->mem2d->PutDataPkt (value, x,y,v);
                return Py_BuildValue("i", 0);
        } else
		return Py_BuildValue("i", -1);
}

//{"get_slice", remote_getslice, METH_VARARGS, "Get Slice/Image: [nx,ny,array]=gxsm.get_slice (ch, v, t)"},

static PyObject* remote_getslice(PyObject *self, PyObject *args)
{
	PI_DEBUG(DBG_L2, "pyremote: getslice");
	long ch,v,t,yi,yn;

	//PyObject *obj;
        
	if (!PyArg_ParseTuple (args, "lllll", &ch, &v, &t, &yi, &yn))
		return Py_BuildValue("i", -1);

	Scan *src =gapp->xsm->GetScanChannel (ch);
        if (src && t >= 0) // select time element
                src->retrieve_time_element (t);
        if (src && (yi+yn) <= src->mem2d->GetNy()){
                g_message ("remote_getslice from mem2d scan data in (dz scaled to unit) CH%d, Ys=%d Yf=%d", (int)ch, (int)yi, (int)(yi+yn));

                // PyObject* PyArray_SimpleNewFromData(int nd, npy_intp const* dims, int typenum, void* data);
                // PyObject *PyArray_FromDimsAndData(int n_dimensions, int dimensions[n_dimensions], int item_type, char *data);
                npy_intp dims[2]; 
                dims[0] = yn;
                dims[1] = src->mem2d->GetNx ();
                g_message ("Creating PyArray: shape %d , %d", dims[0], dims[1]);
                double *darr2 = (double*) malloc(sizeof(double) * dims[0]*dims[1]);
                double *dp=darr2;
                int yf = yi+yn;

                if (v >= 0) // use v value
                        for (int y=yi; y<yf; ++y)
                                for (int x=0; x<dims[1]; ++x)
                                        *dp++ = src->mem2d->data->Z(x,y,v)*src->data.s.dz;
                else // current
                        for (int y=yi; y<yf; ++y)
                                for (int x=0; x<dims[1]; ++x)
                                        *dp++ = src->mem2d->data->Z(x,y)*src->data.s.dz;

                g_message ("TEST POINT: if a segfault happens past this point, there is a clash between python+numpy running vs. gxsm4 is been compiled/linked with. A custom Python Venv can cause that. Please align versions.");
                PyObject* pyarr = PyArray_SimpleNewFromData(2, dims, NPY_DOUBLE, (void*)darr2);
                PyArray_ENABLEFLAGS((PyArrayObject*) pyarr, NPY_ARRAY_OWNDATA);
                return pyarr; // new reference, owns darr2 -> freed with the array (Py_BuildValue("O") leaked the whole copy per call)
        } else
		return Py_BuildValue("i", -1);

	return Py_BuildValue("i", 0);
}

static PyObject* remote_getslice_v(PyObject *self, PyObject *args)
{
	PI_DEBUG(DBG_L2, "pyremote: getslice_v");
	long ch,xl,t,yi,yn;

	//PyObject *obj;
        
	if (!PyArg_ParseTuple (args, "lllll", &ch, &xl, &t, &yi, &yn))
		return Py_BuildValue("i", -1);

        int x = (int)xl;
        
	Scan *src =gapp->xsm->GetScanChannel (ch);
        if (src && t >= 0) // select time element
                src->retrieve_time_element (t);
        if (src && (yi+yn) <= src->mem2d->GetNy()){
                g_message ("remote_getslice_v from mem2d scan data in (dz scaled to unit) CH%d, Ys=%d Yf=%d", (int)ch, (int)yi, (int)(yi+yn));

                // PyObject* PyArray_SimpleNewFromData(int nd, npy_intp const* dims, int typenum, void* data);
                // PyObject *PyArray_FromDimsAndData(int n_dimensions, int dimensions[n_dimensions], int item_type, char *data);
                npy_intp dims[2]; 
                dims[0] = yn;
                dims[1] = src->mem2d->GetNv ();
                g_message ("Creating PyArray: shape %d , %d", dims[0], dims[1]);
                double *darr2 = (double*) malloc(sizeof(double) * dims[0]*dims[1]);
                double *dp=darr2;
                int yf = yi+yn;

                for (int y=yi; y<yf; ++y)
                        for (int v=0; v<dims[1]; ++v)
                                *dp++ = src->mem2d->data->Z(x,y,v)*src->data.s.dz;
                
                g_message ("TEST POINT: if a segfault happens past this point, there is a clash between python+numpy running vs. gxsm4 is been compiled/linked with. A custom Python Venv can cause that. Please align versions.");
                PyObject* pyarr = PyArray_SimpleNewFromData(2, dims, NPY_DOUBLE, (void*)darr2);
                PyArray_ENABLEFLAGS((PyArrayObject*) pyarr, NPY_ARRAY_OWNDATA);
                return pyarr; // new reference, owns darr2 -> freed with the array (Py_BuildValue("O") leaked the whole copy per call)
        } else
		return Py_BuildValue("i", -1);

	return Py_BuildValue("i", 0);
}

//	{"get_probe_event", remote_getprobe_event, METH_VARARGS, "Get Probe Event Data from Scan in channel ch, nth: [nx,ny,array]=gxsm.get_probe_event (ch, nth)"},

static PyObject* remote_getprobe_event(PyObject *self, PyObject *args)
{
	PI_DEBUG(DBG_L2, "pyremote: getprobe_events");
	long ch, nth;
        int sn=0;

	//PyObject *obj;
        
	if (!PyArg_ParseTuple (args, "ll", &ch, &nth))
		return Py_BuildValue("i", -1);

	Scan *src =gapp->xsm->GetScanChannel (ch);
        
        if (src){

                if (nth == -99){ //
                        g_message ("remote_getprobe_events -- cleanup: removing probe events data from scan");
                        src->mem2d->RemoveScanEvents ();
                        return Py_BuildValue("i", 0);
                }
                
                g_message ("remote_getprobe_events data from mem2d scan data, looking for ProbeEvent #%d", nth);

                // PyObject* PyArray_SimpleNewFromData(int nd, npy_intp const* dims, int typenum, void* data);
                // PyObject *PyArray_FromDimsAndData(int n_dimensions, int dimensions[n_dimensions], int item_type, char *data);
                npy_intp dims[2];
                npy_intp dimsxy[1] = {4};
                                
                GSList *probe_entry_list = src->mem2d->ReportProbeEvents ();
                GSList *pel = probe_entry_list;
                while (pel){
                        ProbeEntry *pe = (ProbeEntry *)pel->data;
                        if (sn == nth || (nth == -1 && !g_slist_next (pel))){
                                dims[0] = pe->get_chunk_size ();  // # size of chunk (=#values/point) ** Note: a chunk is a set of values for one point in time (t,x,y,z....)_0, (t,x,y,z....)_1, ...
                                dims[1] = pe->get_num_sets ();    // # number of chunks or points in probe event

                                double xy[4] = {0.,0.,0.,0.};
                                if (pe->get_parent_scan_event ())
                                        pe->get_parent_scan_event ()->get_position (xy[0], xy[1]);
                                else
                                        g_message ("WARNING: can not get position");

                                src->World2Pixel (xy[0],xy[1], xy[2], xy[3]);
                                
                                g_message ("Creating PyArray for probe data event #%d: shape %d , %d @XY %g %g, ji: %g %g", sn, dims[0], dims[1], xy[0], xy[1], xy[2], xy[3]);
                                double *darr2 = (double*) malloc(sizeof(double) * dims[0]*dims[1]);
                                double *dp=darr2;

                                //pe->print ();
                                
                                PyObject *ret    = PyTuple_New(4);
                                PyObject *labels = PyTuple_New(dims[0]);
                                PyObject *units  = PyTuple_New(dims[0]);
                                for (int s=0; s<dims[0]; ++s){
                                        std::cout << pe->get_label (s) << " in (" <<  pe->get_unit_symbol (s) << ") ";
                                        PyTuple_SetItem(labels, s, PyUnicode_FromString( pe->get_label (s) ));
                                        PyTuple_SetItem(units,  s, PyUnicode_FromString( pe->get_unit_symbol (s) ));
                                        for (int i=0; i<dims[1]; ++i)
                                                *dp++ = pe->get (i,s);
                                }

                                double *darrxy = (double*) malloc(sizeof(double) * dimsxy[0]);
                                dp=darrxy;
                                for (int s=0; s<dimsxy[0]; ++s) *dp++=xy[s];
                        
                                PyObject* pyarr = PyArray_SimpleNewFromData(2, dims, NPY_DOUBLE, (void*)darr2);
                                PyObject* pyarrposxy = PyArray_SimpleNewFromData(1, dimsxy, NPY_DOUBLE, (void*)darrxy);
                                PyArray_ENABLEFLAGS((PyArrayObject*) pyarr, NPY_ARRAY_OWNDATA);
                                PyArray_ENABLEFLAGS((PyArrayObject*) pyarrposxy, NPY_ARRAY_OWNDATA); // darrxy is malloc'ed too

                                PyTuple_SetItem(ret, 0, pyarr );
                                PyTuple_SetItem(ret, 1, labels );
                                PyTuple_SetItem(ret, 2, units );
                                PyTuple_SetItem(ret, 3, pyarrposxy );

                                return ret; // Python code will receive list (data_nparray, labels, units)
                        }                        
                        pel = g_slist_next (pel);
                        sn++;
                }
        }
        g_message ("remote_getprobe_events ProbeEvent #%d not found. # Events available: %d", nth, sn);
        return Py_BuildValue("i", sn);

}






static PyObject* remote_get_x_lookup(PyObject *self, PyObject *args)
{
	PI_DEBUG(DBG_L2, "pyremote:get_x_lookup");

	long ch, i;

	if (!PyArg_ParseTuple (args, "ll", &ch, &i))
		return Py_BuildValue("d", 0.);

	Scan *src = main_get_gapp()->xsm->GetScanChannel (ch);
        if (src)
                return Py_BuildValue("d", src->mem2d->data->GetXLookup(i));
        else
		return Py_BuildValue("d", 0.);
}

static PyObject* remote_get_y_lookup(PyObject *self, PyObject *args)
{
	PI_DEBUG(DBG_L2, "pyremote:get_x_lookup");

	long ch, i;

	if (!PyArg_ParseTuple (args, "ll", &ch, &i))
		return Py_BuildValue("d", 0.);

	Scan *src = main_get_gapp()->xsm->GetScanChannel (ch);
        if (src)
                return Py_BuildValue("d", src->mem2d->data->GetYLookup(i));
        else
		return Py_BuildValue("d", 0.);
}

static PyObject* remote_get_v_lookup(PyObject *self, PyObject *args)
{
	PI_DEBUG(DBG_L2, "pyremote:get_x_lookup");

	long ch, i;

	if (!PyArg_ParseTuple (args, "ll", &ch, &i))
		return Py_BuildValue("d", 0.);

	Scan *src = main_get_gapp()->xsm->GetScanChannel (ch);
        if (src)
                return Py_BuildValue("d", src->mem2d->data->GetVLookup(i));
        else
		return Py_BuildValue("d", 0.);
}


static PyObject* remote_set_global_share_parameter(PyObject *self, PyObject *args)
{
	PI_DEBUG(DBG_L2, "pyremote:set_global_share_parmeter");

	gchar *key;
        double x;

	if (!PyArg_ParseTuple (args, "sd", &key, &x))
		return Py_BuildValue("d", 0.);

        GSettings *global_settings = g_settings_new (GXSM_RES_BASE_PATH_DOT ".global");
        //g_settings_set_double (global_settings, "math-global-share-variable-radius", edge_radius);
        g_message ("Previous value of key global.%s = %g, new = %g", key, g_settings_get_double (global_settings, key), x);
        g_settings_set_double (global_settings, key, x);
        g_clear_object (&global_settings);
        
        return Py_BuildValue("d", x);
}


static PyObject* remote_set_x_lookup(PyObject *self, PyObject *args)
{
	PI_DEBUG(DBG_L2, "pyremote:get_x_lookup");

	long ch, i;
        double v;

	if (!PyArg_ParseTuple (args, "lld", &ch, &i, &v))
		return Py_BuildValue("d", 0.);

	Scan *src = main_get_gapp()->xsm->GetScanChannel (ch);
        if (src){
                src->mem2d->data->SetXLookup(i, v);
                return Py_BuildValue("d", src->mem2d->data->GetXLookup(i));
        } else
		return Py_BuildValue("d", 0.);
}

static PyObject* remote_set_y_lookup(PyObject *self, PyObject *args)
{
	PI_DEBUG(DBG_L2, "pyremote:get_x_lookup");

	long ch, i;
        double v;

	if (!PyArg_ParseTuple (args, "lld", &ch, &i, &v))
		return Py_BuildValue("d", 0.);

	Scan *src = main_get_gapp()->xsm->GetScanChannel (ch);
        if (src){
                src->mem2d->data->SetYLookup(i, v);
                return Py_BuildValue("d", src->mem2d->data->GetYLookup(i));
        } else
		return Py_BuildValue("d", 0.);
}

static PyObject* remote_set_v_lookup(PyObject *self, PyObject *args)
{
	PI_DEBUG(DBG_L2, "pyremote:get_x_lookup");

	long ch, i;
        double v;

	if (!PyArg_ParseTuple (args, "lld", &ch, &i, &v))
		return Py_BuildValue("d", 0.);

	Scan *src = main_get_gapp()->xsm->GetScanChannel (ch);
        if (src){
                src->mem2d->data->SetVLookup(i, v);
                return Py_BuildValue("d", src->mem2d->data->GetVLookup(i));
        } else
		return Py_BuildValue("d", 0.);
}


static PyObject* remote_getobject(PyObject *self, PyObject *args)
{
	PI_DEBUG(DBG_L2, "pyremote:getobject");

	long ch, nth;
        
	if (!PyArg_ParseTuple (args, "ll", &ch, &nth))
		return Py_BuildValue("s", "Invalid Parameters. [ll]: ch, nth");

	Scan *src = main_get_gapp()->xsm->GetScanChannel (ch);
        if (src){
                int n_obj = src->number_of_object ();
                if (nth < n_obj){
                        scan_object_data *obj_data = src->get_object_data (nth);
                        double xy[6] = {0.,0., 0.,0., 0.,0.};
                        if (obj_data){
                                obj_data->get_xy_i_pixel (0, xy[0], xy[1]);
                                if (obj_data->get_num_points () > 1){
                                        obj_data->get_xy_i_pixel (1, xy[2], xy[3]);
                                        if (obj_data->get_num_points () > 2){
                                                obj_data->get_xy_i_pixel (2, xy[4], xy[5]);
                                                return Py_BuildValue("sdddddd", obj_data->get_name (), xy[0], xy[1], xy[2], xy[3], xy[4], xy[5]);
                                        } else
                                                return Py_BuildValue("sdddd", obj_data->get_name (), xy[0], xy[1], xy[2], xy[3]);
                                } else
                                        return Py_BuildValue("sdd", obj_data->get_name (), xy[0], xy[1]);
                        }
                        else
                                return Py_BuildValue("sdd", "None", 0, 0);                        
                }
        }
        return Py_BuildValue("s", "None");
}



static gboolean main_context_getobject_action_from_thread (gpointer user_data){
        IDLE_from_thread_data *idle_data = (IDLE_from_thread_data *) user_data;
        // NOT THREAD SAFE GUI OPERATION TRIGGER HERE
	long ch;
        gchar *objnameid;
        gchar *action;
        idle_data->ret = -1;
        
	if (!PyArg_ParseTuple (idle_data->args, "lss", &ch, &objnameid, &action)){
                UNSET_WAIT_JOIN_MAIN;
                return G_SOURCE_REMOVE;
        }

	Scan *src =gapp->xsm->GetScanChannel (ch);
        if (src){
                int n_obj = src->number_of_object ();
                for (int i=0; i < n_obj; ++i){
                        scan_object_data *obj_data = src->get_object_data (i);
                        if (obj_data){
                                if (!strcmp (action, "REMOVE-ALL")){
                                        if (!strncmp (obj_data->get_name (), objnameid, strlen(objnameid))){ // part match?
                                                ViewControl *vc = src->view->Get_ViewControl ();
                                                vc->remove_object ((VObject *)obj_data, vc);
                                                n_obj = src->number_of_object ();
                                                --i;
                                                idle_data->ret = 0;
                                                continue;
                                        }
                                }
                                if (!strcmp (obj_data->get_name (), objnameid)){ // match?
                                        if (!strcmp (action, "GET-COORDS")){
                                                obj_data->SetUpScan ();
                                                idle_data->ret = 0;
                                        }
                                        else if (!strcmp (action, "SET-OFFSET")){
                                                obj_data->set_offset ();
                                                idle_data->ret = 0;
                                        }
                                        else if (!strncmp (action, "SET-LABEL-TO:",13)){
                                                obj_data->set_object_label (&action[13]);
                                                idle_data->ret = 0;
                                        }
                                        else if (!strcmp (action, "REMOVE")){
                                                ViewControl *vc = src->view->Get_ViewControl ();
                                                vc->remove_object ((VObject *)obj_data, vc);
                                                idle_data->ret = 0;
                                        }
                                        UNSET_WAIT_JOIN_MAIN;
                                        return G_SOURCE_REMOVE;
                                }
                        }
                }
        }
        UNSET_WAIT_JOIN_MAIN;
        return G_SOURCE_REMOVE;
}

static PyObject* remote_getobject_action(PyObject *self, PyObject *args)
{
	PI_DEBUG(DBG_L2, "pyremote:getobject_getcoords_setup_scan");
        IDLE_from_thread_data idle_data;
        idle_data.self = self;
        idle_data.args = args;
        idle_data.wait_join = true;
        g_idle_add (main_context_getobject_action_from_thread, (gpointer)&idle_data);
        WAIT_JOIN_MAIN;
        if (idle_data.ret)
                return Py_BuildValue("s", "Invalid Parameters. [lls]: ch, objname-id, action=[GET_COORDS, SET-OFFSET, SET-LABEL-TO:{LABEL}, REMOVE]");
        else 
                return Py_BuildValue("s", "OK");

}

static gboolean main_context_addmobject_from_thread (gpointer user_data){
        IDLE_from_thread_data *idle_data = (IDLE_from_thread_data *) user_data;
        // NOT THREAD SAFE GUI OPERATION TRIGGER HERE
	long ch,grp,x,y;
        double size = 1.0;
        gchar *id;
        idle_data->ret = -1;
        
	if (!PyArg_ParseTuple (idle_data->args, "lsllld", &ch, &id, &grp, &x, &y, &size)){
		//return Py_BuildValue("s", "Invalid Parameters. [ll]: ch, nth");
                UNSET_WAIT_JOIN_MAIN;
                return G_SOURCE_REMOVE;
        }

	const gchar *marker_group[] = { 
		"*Marker:red", "*Marker:green", "*Marker:blue", "*Marker:yellow", "*Marker:cyan", "*Marker:magenta",  
		NULL };
	PI_DEBUG(DBG_L2, "pyremote:putobject");
      
	Scan *src =gapp->xsm->GetScanChannel (ch);
        if (!strncmp(id,"Rectangle",9)){
                VObject *vo;
                double xy[4];
                gfloat c[4] = { 1.,0.,0.,1.};
                int spc[2][2] = {{0,0},{0,0}};
                int sp00[2] = {1,1};
                src->Pixel2World ((int)round(x-size/2), (int)round(y-size/2), xy[0], xy[1]);
                src->Pixel2World ((int)round(x+size/2), (int)round(y+size/2), xy[2], xy[3]);
                (src->view->Get_ViewControl ())->AddObject (vo = new VObRectangle ((src->view->Get_ViewControl ())->canvas, xy, FALSE, VOBJ_COORD_ABSOLUT, id, 1.0));
                vo->set_obj_name (id);
                vo->set_custom_label_font ("Sans Bold 12");
                vo->set_custom_label_color (c);
                if (grp>0){
                        gfloat fillcolor[4];
                        gfloat outlinecolor[4];
                        for(int j=0; j<4; j++){
                                int sh = 24-(8*j);
                                fillcolor[j] = outlinecolor[j] = (gfloat)((grp&(0xff << sh) >> sh)) / 256.;
                        }
                        outlinecolor[3] = 0.0;
                        vo->set_color_to_custom (fillcolor, outlinecolor);
                }
                vo->set_on_spacetime  (sp00[0] ? FALSE:TRUE, spc[0]);
                vo->set_off_spacetime (sp00[1] ? FALSE:TRUE, spc[1]);
                vo->show_label (true);
                vo->lock_object (true);
                vo->remake_node_markers ();
        } else if (!strncmp(id,"Point",5)){
                VObject *vo;
                double xy[2];
                gfloat c[4] = { 1.,0.,0.,1.};
                int spc[2][2] = {{0,0},{0,0}};
                int sp00[2] = {1,1};
                src->Pixel2World ((int)round(x), (int)round(y), xy[0], xy[1]);
                (src->view->Get_ViewControl ())->AddObject (vo = new VObPoint ((src->view->Get_ViewControl ())->canvas, xy, FALSE, VOBJ_COORD_ABSOLUT, id, 1.0));
                vo->set_obj_name (id);
                vo->set_custom_label_font ("Sans Bold 12");
                vo->set_custom_label_color (c);
                if (grp>0){
                        gfloat fillcolor[4];
                        gfloat outlinecolor[4];
                        for(int j=0; j<4; j++){
                                int sh = 24-(8*j);
                                fillcolor[j] = outlinecolor[j] = (gfloat)((grp&(0xff << sh) >> sh)) / 256.;
                        }
                        outlinecolor[3] = 0.0;
                        vo->set_color_to_custom (fillcolor, outlinecolor);
                }
                vo->set_on_spacetime  (sp00[0] ? FALSE:TRUE, spc[0]);
                vo->set_off_spacetime (sp00[1] ? FALSE:TRUE, spc[1]);
                vo->show_label (true);
                vo->lock_object (true);
                vo->remake_node_markers ();
        } else if (grp == -1 || !strncmp(id,"xy",2)){
                if (size < 0. || size > 10.) size = 1.0;
                grp = 5;
                VObject *vo;
                double xy[2];
                gfloat c[4] = { 1.,0.,0.,1.};
                int spc[2][2] = {{0,0},{0,0}};
                int sp00[2] = {1,1};
                double px,py,pz;
                // gapp->xsm->hardware->RTQuery ("P", px, py, pz); // get Tip Position in pixels
                idle_rtquery ("P", px, py, pz); // get Tip Position in pixels
                src->Pixel2World ((int)round(px), (int)round(py), xy[0], xy[1]);
                gchar *lab = g_strdup_printf ("M%s XYZ=%g,%g,%g",id, px,py,pz);
                (src->view->Get_ViewControl ())->AddObject (vo = new VObPoint ((src->view->Get_ViewControl ())->canvas, xy, FALSE, VOBJ_COORD_ABSOLUT, lab, size));
                g_free (lab);
                vo->set_obj_name (marker_group[grp]);
                vo->set_custom_label_font ("Sans Bold 12");
                vo->set_custom_label_color (c);
                vo->set_on_spacetime  (sp00[0] ? FALSE:TRUE, spc[0]);
                vo->set_off_spacetime (sp00[1] ? FALSE:TRUE, spc[1]);
                vo->show_label (true);
                vo->lock_object (true);
                vo->remake_node_markers ();
        } else {
                if (size < 0. || size > 10.) size = 1.0;

                if (grp < 0 || grp > 6) grp=0; // silently set 0 if out of range
        
                if (src->view->Get_ViewControl ()){
                        VObject *vo;
                        double xy[2];
                        gfloat c[4] = { 1.,0.,0.,1.};
                        int spc[2][2] = {{0,0},{0,0}};
                        int sp00[2] = {1,1};
                        src->Pixel2World ((int)round(x), (int)round(y), xy[0], xy[1]);
                        gchar *lab = g_strdup_printf ("M%s",id);
                        (src->view->Get_ViewControl ())->AddObject (vo = new VObPoint ((src->view->Get_ViewControl ())->canvas, xy, FALSE, VOBJ_COORD_ABSOLUT, lab, size));
                        g_free (lab);
                        vo->set_obj_name (marker_group[grp]);
                        vo->set_custom_label_font ("Sans Bold 12");
                        vo->set_custom_label_color (c);
                        vo->set_on_spacetime  (sp00[0] ? FALSE:TRUE, spc[0]);
                        vo->set_off_spacetime (sp00[1] ? FALSE:TRUE, spc[1]);
                        vo->show_label (true);
                        vo->lock_object (true);
                        vo->remake_node_markers ();
                }
        }
        idle_data->ret = 0;
       
        UNSET_WAIT_JOIN_MAIN;
        return G_SOURCE_REMOVE;
}


static PyObject* remote_addmobject(PyObject *self, PyObject *args)
{
        IDLE_from_thread_data idle_data;
        idle_data.self = self;
        idle_data.args = args;
        idle_data.wait_join = true;
        g_idle_add (main_context_addmobject_from_thread, (gpointer)&idle_data);
        WAIT_JOIN_MAIN;
        if (idle_data.ret)
                return Py_BuildValue("s", "Invalid Parameters. [ll]: ch, nth");
        else 
                return Py_BuildValue("s", "OK");
}

static PyObject* remote_stopscan(PyObject *self, PyObject *args)
{
	PI_DEBUG(DBG_L2, "pyremote: Stopping scan");
        IDLE_from_thread_data idle_data;
        idle_data.string = "Toolbar_Scan_Stop";
        idle_data.wait_join = true;
        g_idle_add (main_context_emit_toolbar_action_from_thread, (gpointer)&idle_data);
        WAIT_JOIN_MAIN;
	return Py_BuildValue("i", 0);
}

static PyObject* remote_waitscan(PyObject *self, PyObject *args)
{
        double x,y,z;
        long block = 0;
	PI_DEBUG_GM (DBG_L2, "pyremote: wait scan");
	if (PyArg_ParseTuple (args, "l", &block)){
                g_usleep(50000);
                if(idle_rtquery ("W",x,y,z) ){
                        if (block){
                                PI_DEBUG_GM (DBG_L2, "pyremote: wait scan (block=%d)-- blocking until ready.", (int) block);
                                while(idle_rtquery ("W",x,y,z) ){
                                        PI_DEBUG_GM (DBG_L2, "pyremote: wait scan blocking, line = %d",gapp->xsm->hardware->RTQuery () );
                                        g_usleep(100000);
                                }
                        }
                        return Py_BuildValue("i",gapp->xsm->hardware->RTQuery () ); // return current y_index of scan
                }else
                        return Py_BuildValue("i", -1); // no scan in progress
        } else {
                PI_DEBUG_GM (DBG_L2, "pyremote: wait scan -- default: blocking until ready.");
                while(idle_rtquery ("W",x,y,z) ){
                        g_usleep(100000);
                        PI_DEBUG_GM (DBG_L2, "pyremote: wait scan, default: block, line = %d",gapp->xsm->hardware->RTQuery () );
                }
        }
        return Py_BuildValue("i", -1); // no scan in progress
}

static PyObject* remote_scaninit(PyObject *self, PyObject *args)
{
	PI_DEBUG_GM (DBG_L2, "pyremote: Initializing scan");
        IDLE_from_thread_data idle_data;
        idle_data.string = "Toolbar_Scan_Init";
        idle_data.wait_join = true;
        g_idle_add (main_context_emit_toolbar_action_from_thread, (gpointer)&idle_data);
        WAIT_JOIN_MAIN;
	return Py_BuildValue("i", 0);
}

static PyObject* remote_scanupdate(PyObject *self, PyObject *args)
{
	PI_DEBUG(DBG_L2, "pyremote: Updating scan (hardware)");
        IDLE_from_thread_data idle_data;
        idle_data.string = "Toolbar_Scan_UpdateParam";
        idle_data.wait_join = true;
        g_idle_add (main_context_emit_toolbar_action_from_thread, (gpointer)&idle_data);
        WAIT_JOIN_MAIN;
	return Py_BuildValue("i", 0);
}

static PyObject* remote_scanylookup(PyObject *self, PyObject *args)
{
	PI_DEBUG(DBG_L2, "pyremote: Scanylookup");
	int value1 = 0;
	double value2 = 0.0;
	if (!PyArg_ParseTuple(args, "ld", &value1, &value2))
		return Py_BuildValue("i", -1);
	PI_DEBUG(DBG_L2,  value1 << " and " << value2 );
	if(value1 && value2){
		gchar *cmd = NULL;
		cmd = g_strdup_printf ("2 %d %g", value1, value2);
		main_get_gapp()->PutPluginData (cmd);
		//main_get_gapp()->signal_emit_toolbar_action ("Toolbar_Scan_SetYLookup");
                IDLE_from_thread_data idle_data;
                idle_data.string = "Toolbar_Scan_SetYLookup";
                idle_data.wait_join = true;
                g_idle_add (main_context_emit_toolbar_action_from_thread, (gpointer)&idle_data);
                WAIT_JOIN_MAIN;
		g_free (cmd);
	}
	return Py_BuildValue("i", 0);
}

static PyObject* remote_scanline(PyObject *self, PyObject *args)
{
	PI_DEBUG(DBG_L2, "pyremote: Scan line");
	int value1 = 0, value2 = 0, value3 = 0;
	if (!PyArg_ParseTuple(args, "lll", &value1, &value2, &value3))
		return Py_BuildValue("i", -1);
	PI_DEBUG(DBG_L2,  value1 << " and " << value2 << " and " << value3);
	PI_DEBUG(DBG_L2, "pyremote: Warning toolbar NYI");
	if(value1){
		gchar *cmd = NULL;
		if(value2 && value3){
			cmd = g_strdup_printf ("3 %d %d %d",
					       value1,
					       value2,
					       value3);
			main_get_gapp()->PutPluginData (cmd);
			//main_get_gapp()->signal_emit_toolbar_action ("Toolbar_Scan_Partial_Line");
                        IDLE_from_thread_data idle_data;
                        idle_data.string = "Toolbar_Scan_Partial_Line";
                        idle_data.wait_join = true;
                        g_idle_add (main_context_emit_toolbar_action_from_thread, (gpointer)&idle_data);
                        WAIT_JOIN_MAIN;
		}
		else{
			cmd = g_strdup_printf ("d %d",
					       value1);
			main_get_gapp()->PutPluginData (cmd);
			//main_get_gapp()->signal_emit_toolbar_action ("Toolbar_Scan_Line");
                        IDLE_from_thread_data idle_data;
                        idle_data.string = "Toolbar_Scan_Line";
                        idle_data.wait_join = true;
                        g_idle_add (main_context_emit_toolbar_action_from_thread, (gpointer)&idle_data);
                        WAIT_JOIN_MAIN;
		}
		g_free (cmd);
	}
	return Py_BuildValue("i", 0);
}

///////////////////////////////////////////////////////////////
// BLOCK III  -- file IO
///////////////////////////////////////////////////////////////

static gboolean main_context_autosave_from_thread (gpointer user_data){
        IDLE_from_thread_data *idle_data = (IDLE_from_thread_data *) user_data;
        // NOT THREAD SAFE GUI OPERATION TRIGGER HERE
        main_get_gapp()->enter_thread_safe_no_gui_mode();
        main_get_gapp()->auto_save_scans ();
        main_get_gapp()->exit_thread_safe_no_gui_mode();
        
        UNSET_WAIT_JOIN_MAIN;
        return G_SOURCE_REMOVE;
}

static PyObject* remote_autosave(PyObject *self, PyObject *args)
{
	PI_DEBUG(DBG_L2, "pyremote: Save All/Update");
        IDLE_from_thread_data idle_data;
        idle_data.wait_join = true;
        g_idle_add (main_context_autosave_from_thread, (gpointer)&idle_data);
        WAIT_JOIN_MAIN;
	return Py_BuildValue("i", (long)main_get_gapp()->xsm->hardware->RTQuery ());
}


static gboolean main_context_autoupdate_from_thread (gpointer user_data){
        IDLE_from_thread_data *idle_data = (IDLE_from_thread_data *) user_data;
        // NOT THREAD SAFE GUI OPERATION TRIGGER HERE
        main_get_gapp()->enter_thread_safe_no_gui_mode();
        main_get_gapp()->auto_update_scans ();
        main_get_gapp()->exit_thread_safe_no_gui_mode();
        
        UNSET_WAIT_JOIN_MAIN;
        return G_SOURCE_REMOVE;
}

static PyObject* remote_autoupdate(PyObject *self, PyObject *args)
{
	PI_DEBUG(DBG_L2, "pyremote: Save All/Update");
        IDLE_from_thread_data idle_data;
        idle_data.wait_join = true;
        g_idle_add (main_context_autoupdate_from_thread, (gpointer)&idle_data);
        WAIT_JOIN_MAIN;
	return Py_BuildValue("i", (long)main_get_gapp()->xsm->hardware->RTQuery ());
}


static gboolean main_context_save_from_thread (gpointer user_data){
        IDLE_from_thread_data *idle_data = (IDLE_from_thread_data *) user_data;
        // NOT THREAD SAFE GUI OPERATION TRIGGER HERE
	main_get_gapp()->xsm->save(MANUAL_SAVE_AS, NULL, -1, TRUE);
        
        UNSET_WAIT_JOIN_MAIN;
        return G_SOURCE_REMOVE;
}

static PyObject* remote_save(PyObject *self, PyObject *args)
{
	PI_DEBUG(DBG_L2, "pyremote: Save");
        IDLE_from_thread_data idle_data;
        idle_data.wait_join = true;
        g_idle_add (main_context_save_from_thread, (gpointer)&idle_data);
        WAIT_JOIN_MAIN;
	return Py_BuildValue("i", 0);
}


static gboolean main_context_saveas_from_thread (gpointer user_data){
        IDLE_from_thread_data *idle_data = (IDLE_from_thread_data *) user_data;
        // NOT THREAD SAFE GUI OPERATION TRIGGER HERE
	gchar* fname = NULL;
	long channel = 0;
        idle_data->ret = -1;
        
	if (!PyArg_ParseTuple(idle_data->args, "ls", &channel, &fname)){
                UNSET_WAIT_JOIN_MAIN;
                return G_SOURCE_REMOVE;
        }
        
	if (fname){
		main_get_gapp()->xsm->save (MANUAL_SAVE_AS, fname, channel, TRUE);
		//main_get_gapp()->xsm->save(TRUE, fname, channel);
                idle_data->ret = 0;
	}

        UNSET_WAIT_JOIN_MAIN;
        return G_SOURCE_REMOVE;
}

static PyObject* remote_saveas(PyObject *self, PyObject *args)
{
	PI_DEBUG(DBG_L2, "pyremote: Save As ");
        IDLE_from_thread_data idle_data;
        idle_data.self = self;
        idle_data.args = args;
        idle_data.wait_join = true;
        g_idle_add (main_context_saveas_from_thread, (gpointer)&idle_data);
        WAIT_JOIN_MAIN;
	return Py_BuildValue("i", idle_data.ret);
}

static gboolean main_context_load_from_thread (gpointer user_data){
        IDLE_from_thread_data *idle_data = (IDLE_from_thread_data *) user_data;
        // NOT THREAD SAFE GUI OPERATION TRIGGER HERE
	gchar* fname = NULL;
	long channel = 0;
        idle_data->ret = -1;
        
	if (!PyArg_ParseTuple(idle_data->args, "ls", &channel, &fname)){
                UNSET_WAIT_JOIN_MAIN;
                return G_SOURCE_REMOVE;
        }
        
	if (fname){
		main_get_gapp()->xsm->ActivateChannel (channel);
		main_get_gapp()->xsm->load (fname);
                idle_data->ret = 0;
	}

        UNSET_WAIT_JOIN_MAIN;
        return G_SOURCE_REMOVE;
}

static PyObject* remote_load(PyObject *self, PyObject *args)
{
	PI_DEBUG(DBG_L2, "pyremote: Loading ");
        IDLE_from_thread_data idle_data;
        idle_data.self = self;
        idle_data.args = args;
        idle_data.wait_join = true;
        g_idle_add (main_context_load_from_thread, (gpointer)&idle_data);
        WAIT_JOIN_MAIN;
	return Py_BuildValue("i", idle_data.ret);
}



static gboolean main_context_import_from_thread (gpointer user_data){
        IDLE_from_thread_data *idle_data = (IDLE_from_thread_data *) user_data;
        // NOT THREAD SAFE GUI OPERATION TRIGGER HERE
	gchar* fname = NULL;
	long channel = 0;
        idle_data->ret = -1;
        
	if (!PyArg_ParseTuple(idle_data->args, "ls", &channel, &fname)){
                UNSET_WAIT_JOIN_MAIN;
                return G_SOURCE_REMOVE;
        }
        
	if (fname){
		main_get_gapp()->xsm->ActivateChannel (channel);
		main_get_gapp()->xsm->load (fname);
                idle_data->ret = 0;
	}

        UNSET_WAIT_JOIN_MAIN;
        return G_SOURCE_REMOVE;
}


static PyObject* remote_import(PyObject *self, PyObject *args)
{
	PI_DEBUG(DBG_L2, "pyremote: Importing ");
        IDLE_from_thread_data idle_data;
        idle_data.self = self;
        idle_data.args = args;
        idle_data.wait_join = true;
        g_idle_add (main_context_import_from_thread, (gpointer)&idle_data);
        WAIT_JOIN_MAIN;
	return Py_BuildValue("i", idle_data.ret);
}

static gboolean main_context_export_from_thread (gpointer user_data){
        IDLE_from_thread_data *idle_data = (IDLE_from_thread_data *) user_data;
        // NOT THREAD SAFE GUI OPERATION TRIGGER HERE
	gchar* fname = NULL;
	long channel = 0;
        idle_data->ret = -1;
        
	if (!PyArg_ParseTuple(idle_data->args, "ls", &channel, &fname)){
                UNSET_WAIT_JOIN_MAIN;
                return G_SOURCE_REMOVE;
        }
        
	if (fname){
		main_get_gapp()->xsm->ActivateChannel (channel);
		main_get_gapp()->xsm->gnuexport (fname);
                idle_data->ret = 0;
	}

        UNSET_WAIT_JOIN_MAIN;
        return G_SOURCE_REMOVE;
}

static PyObject* remote_export(PyObject *self, PyObject *args)
{
	PI_DEBUG(DBG_L2, "pyremote: Exporting ");
        IDLE_from_thread_data idle_data;
        idle_data.self = self;
        idle_data.args = args;
        idle_data.wait_join = true;
        g_idle_add (main_context_export_from_thread, (gpointer)&idle_data);
        WAIT_JOIN_MAIN;
	return Py_BuildValue("i", idle_data.ret);
}

static gboolean main_context_save_drawing_from_thread (gpointer user_data){
        IDLE_from_thread_data *idle_data = (IDLE_from_thread_data *) user_data;
        // NOT THREAD SAFE GUI OPERATION TRIGGER HERE
	gchar* fname = NULL;
	long channel = 0;
        long time_index = 0;
        long layer_index = 0;

        idle_data->ret = -1;
        
 	if (!PyArg_ParseTuple(idle_data->args, "llls", &channel, &time_index, &layer_index, &fname)){
                UNSET_WAIT_JOIN_MAIN;
                return G_SOURCE_REMOVE;
        }
        
	if (fname){
		main_get_gapp()->xsm->ActivateChannel (channel);
                ViewControl* vc =main_get_gapp()->xsm->GetActiveScan()->view->Get_ViewControl();

                if (!vc){
                        UNSET_WAIT_JOIN_MAIN;
                        return G_SOURCE_REMOVE;
                }
                
                main_get_gapp()->xsm->data.display.vlayer = layer_index;
                main_get_gapp()->xsm->data.display.vframe = time_index;
                App::spm_select_layer (NULL, gapp);
                App::spm_select_time (NULL, gapp);
                
                main_get_gapp()->xsm->GetActiveScan()->mem2d_time_element (time_index)->SetLayer (layer_index);
                vc->view_file_save_drawing (fname);
                idle_data->ret = 0;
	}

        UNSET_WAIT_JOIN_MAIN;
        return G_SOURCE_REMOVE;
}

static PyObject* remote_save_drawing (PyObject *self, PyObject *args)
{
	PI_DEBUG(DBG_L2, "pyremote: save drawing ");
        IDLE_from_thread_data idle_data;
        idle_data.self = self;
        idle_data.args = args;
        idle_data.wait_join = true;
        g_idle_add (main_context_save_drawing_from_thread, (gpointer)&idle_data);
        WAIT_JOIN_MAIN;
	return Py_BuildValue("i", idle_data.ret);
}

///////////////////////////////////////////////////////////////
// BLOCK IV
///////////////////////////////////////////////////////////////

// gxsm.screenshot_window ('title regex', 'path.png' [, scale]) and gxsm.list_windows (): read-only helpers for the
// automatic screenshots of the manual (docs/manual, 2026-12-22). The window's own content is rendered with the GTK4
// snapshot API (no compositor / screenshot portal needed, works on X11 and Wayland); the window frame is not
// included. Return: 0 ok, -1 bad arguments, -2 no visible window matches, -3 rendering or saving failed.
static GtkWindow* find_window_by_title_regex (const gchar *pattern){
        GListModel *tl = gtk_window_get_toplevels ();
        GtkWindow *found = NULL;
        for (guint i=0; i < g_list_model_get_n_items (tl) && !found; ++i){
                GtkWindow *w = GTK_WINDOW (g_list_model_get_item (tl, i));
                const gchar *t = gtk_window_get_title (w);
                if (t && gtk_widget_get_visible (GTK_WIDGET (w)) && g_regex_match_simple (pattern, t, (GRegexCompileFlags)0, (GRegexMatchFlags)0))
                        found = w;
                g_object_unref (w);
        }
        return found;
}

// Render a window into a PNG. Must run when the window has a valid allocation (end of a frame's layout phase):
// windows whose labels are updated by timers (HUD, Pan View, RP-SPM / PACPLL readings) are almost always
// waiting for a relayout, and GTK does not snapshot a widget without a current allocation.
static gint screenshot_widget_to_png (GtkWidget *w, const gchar *pattern, const gchar *path, double scale){
        gint ret;
        int wd = gtk_widget_get_width (w);
        int ht = gtk_widget_get_height (w);
        if (scale <= 0.) scale = gtk_widget_get_scale_factor (w);
        // return codes: -3 window has no size, -4 empty snapshot, -5 render failed, -6 PNG save failed
        ret = -3;
        if (wd > 0 && ht > 0){
                // 1st: let the window draw itself now (fresh, all children re-snapshotted).
                // The widget paintable only reuses the window's cached render node, which is empty or
                // incomplete for live windows (timers / stream updates invalidate content all the time).
                GskRenderNode *node = NULL;
                GtkWidgetClass *klass = GTK_WIDGET_GET_CLASS (w);
                if (klass->snapshot){
                        GtkSnapshot *snap = gtk_snapshot_new ();
                        gtk_snapshot_scale (snap, scale, scale);
                        klass->snapshot (w, snap);
                        node = gtk_snapshot_free_to_node (snap);
                }
                GdkPaintable *paintable = NULL;
                if (!node){ // 2nd: cached render node via the widget paintable
                        paintable = gtk_widget_paintable_new (w);
                        GtkSnapshot *snap = gtk_snapshot_new ();
                        gtk_snapshot_scale (snap, scale, scale);
                        gdk_paintable_snapshot (paintable, GDK_SNAPSHOT (snap), wd, ht);
                        node = gtk_snapshot_free_to_node (snap);
                }
                ret = -4;
                if (node){
                        graphene_rect_t vp = GRAPHENE_RECT_INIT (0.f, 0.f, (float)(wd*scale), (float)(ht*scale));
                        GdkTexture *tex = NULL;
                        GskRenderer *renderer = gtk_native_get_renderer (GTK_NATIVE (w));
                        if (renderer)
                                tex = gsk_renderer_render_texture (renderer, node, &vp);
                        if (!tex){
                                // fallback: own CPU (cairo) renderer -- independent of the window's GPU renderer state
                                GskRenderer *cr = gsk_cairo_renderer_new ();
#if GTK_CHECK_VERSION(4,14,0)
                                gboolean ok = gsk_renderer_realize_for_display (cr, gtk_widget_get_display (w), NULL);
#else
                                gboolean ok = gsk_renderer_realize (cr, NULL, NULL);
#endif
                                if (ok){
                                        tex = gsk_renderer_render_texture (cr, node, &vp);
                                        gsk_renderer_unrealize (cr);
                                }
                                g_object_unref (cr);
                                if (tex)
                                        g_message ("pyremote screenshot_window: GPU render failed for '%s', used cairo fallback", pattern);
                        }
                        ret = -5;
                        if (tex){
                                ret = gdk_texture_save_to_png (tex, path) ? 0 : -6;
                                g_object_unref (tex);
                        }
                        gsk_render_node_unref (node);
                }
                if (paintable) g_object_unref (paintable);
        }
        return ret;
}

typedef struct {
        IDLE_from_thread_data *idle_data;
        GtkWidget *w;
        GdkFrameClock *clock;
        gulong paint_handler;
        guint timeout_id;
        gchar *pattern, *path;
        double scale;
} ScreenshotJob;

static void screenshot_job_finish (ScreenshotJob *job){
        if (job->paint_handler) g_signal_handler_disconnect (job->clock, job->paint_handler);
        if (job->timeout_id) g_source_remove (job->timeout_id);
        job->idle_data->ret = screenshot_widget_to_png (job->w, job->pattern, job->path, job->scale);
        IDLE_from_thread_data *idle_data = job->idle_data;
        g_object_unref (job->clock);
        g_object_unref (job->w);
        g_free (job->pattern); g_free (job->path);
        g_free (job);
        UNSET_WAIT_JOIN_MAIN;
}

static void screenshot_after_layout (GdkFrameClock *clock, gpointer data){
        ScreenshotJob *job = (ScreenshotJob*) data;
        job->paint_handler = 0; // disconnected in finish
        g_signal_handlers_disconnect_by_func (clock, (gpointer) screenshot_after_layout, data);
        screenshot_job_finish (job);
}

static gboolean screenshot_timeout (gpointer data){
        // no frame painted in time (e.g. the compositor throttles a fully hidden window): try anyway
        ScreenshotJob *job = (ScreenshotJob*) data;
        job->timeout_id = 0;
        screenshot_job_finish (job);
        return G_SOURCE_REMOVE;
}

static gboolean main_context_screenshot_window_from_thread (gpointer user_data){
        IDLE_from_thread_data *idle_data = (IDLE_from_thread_data *) user_data;
        const gchar *pattern = NULL;
        const gchar *path = NULL;
        double scale = 0.;
        idle_data->ret = -1;
	if (!PyArg_ParseTuple (idle_data->args, "ss|d", &pattern, &path, &scale)){
                UNSET_WAIT_JOIN_MAIN;
                return G_SOURCE_REMOVE;
        }
        GtkWindow *win = find_window_by_title_regex (pattern);
        if (!win){
                idle_data->ret = -2;
                UNSET_WAIT_JOIN_MAIN;
                return G_SOURCE_REMOVE;
        }
        GtkWidget *w = GTK_WIDGET (win);
        GdkFrameClock *clock = gtk_widget_get_frame_clock (w);
        if (!clock){ // not realized: render right away
                idle_data->ret = screenshot_widget_to_png (w, pattern, path, scale);
                UNSET_WAIT_JOIN_MAIN;
                return G_SOURCE_REMOVE;
        }
        // capture at the end of the next frame's layout phase (connected after GTK's own layout handlers):
        // all allocations are fresh and nothing was painted yet. After the paint some windows (RPSPMC readings)
        // are already invalidated again and GTK would skip their content.
        ScreenshotJob *job = g_new0 (ScreenshotJob, 1);
        job->idle_data = idle_data;
        job->w = GTK_WIDGET (g_object_ref (w));
        job->clock = GDK_FRAME_CLOCK (g_object_ref (clock));
        job->pattern = g_strdup (pattern);
        job->path = g_strdup (path);
        job->scale = scale;
        job->paint_handler = g_signal_connect_after (clock, "layout", G_CALLBACK (screenshot_after_layout), job);
        job->timeout_id = g_timeout_add (1000, screenshot_timeout, job);
        gdk_frame_clock_request_phase (clock, GDK_FRAME_CLOCK_PHASE_LAYOUT); // make sure a layout phase runs
        gtk_widget_queue_draw (w);
        return G_SOURCE_REMOVE;
}

static PyObject* remote_screenshot_window (PyObject *self, PyObject *args)
{
	PI_DEBUG(DBG_L2, "pyremote: screenshot window ");
        IDLE_from_thread_data idle_data;
        idle_data.self = self;
        idle_data.args = args;
        idle_data.wait_join = true;
        g_idle_add (main_context_screenshot_window_from_thread, (gpointer)&idle_data);
        WAIT_JOIN_MAIN;
	return Py_BuildValue("i", idle_data.ret);
}

static gboolean main_context_list_windows_from_thread (gpointer user_data){
        IDLE_from_thread_data *idle_data = (IDLE_from_thread_data *) user_data;
        GString *s = g_string_new (NULL);
        GListModel *tl = gtk_window_get_toplevels ();
        for (guint i=0; i < g_list_model_get_n_items (tl); ++i){
                GtkWindow *w = GTK_WINDOW (g_list_model_get_item (tl, i));
                const gchar *t = gtk_window_get_title (w);
                if (t && gtk_widget_get_visible (GTK_WIDGET (w)))
                        g_string_append_printf (s, "%s%s", s->len ? "\n" : "", t);
                g_object_unref (w);
        }
        idle_data->string = g_string_free (s, FALSE);
        idle_data->ret = 0;
        UNSET_WAIT_JOIN_MAIN;
        return G_SOURCE_REMOVE;
}

static PyObject* remote_list_windows (PyObject *self, PyObject *args)
{
	PI_DEBUG(DBG_L2, "pyremote: list windows ");
        IDLE_from_thread_data idle_data;
        idle_data.self = self;
        idle_data.args = args;
        idle_data.string = NULL;
        idle_data.wait_join = true;
        g_idle_add (main_context_list_windows_from_thread, (gpointer)&idle_data);
        WAIT_JOIN_MAIN;
        PyObject *ret = Py_BuildValue ("s", idle_data.string ? idle_data.string : "");
        g_free ((gpointer)idle_data.string);
	return ret;
}

static gboolean main_context_set_view_indices_from_thread (gpointer user_data){
        IDLE_from_thread_data *idle_data = (IDLE_from_thread_data *) user_data;
        // NOT THREAD SAFE GUI OPERATION TRIGGER HERE
	long channel = 0;
        long time_index = 0;
        long layer_index = 0;
        idle_data->ret = -1;
        
	if (!PyArg_ParseTuple(idle_data->args, "lll", &channel, &time_index, &layer_index)){
                UNSET_WAIT_JOIN_MAIN;
                return G_SOURCE_REMOVE;
        }
        
        main_get_gapp()->xsm->ActivateChannel (channel);
        main_get_gapp()->xsm->data.display.vlayer = layer_index;
        main_get_gapp()->xsm->data.display.vframe = time_index;
        App::spm_select_layer (NULL, gapp);
        App::spm_select_time (NULL, gapp);
        main_get_gapp()->xsm->GetActiveScan()->mem2d_time_element (time_index)->SetLayer (layer_index);
        idle_data->ret = 0;

        UNSET_WAIT_JOIN_MAIN;
        return G_SOURCE_REMOVE;
}



static PyObject* remote_set_view_indices (PyObject *self, PyObject *args)
{
	PI_DEBUG(DBG_L2, "pyremote: save drawing ");
        IDLE_from_thread_data idle_data;
        idle_data.self = self;
        idle_data.args = args;
        idle_data.wait_join = true;
        g_idle_add (main_context_set_view_indices_from_thread, (gpointer)&idle_data);
        WAIT_JOIN_MAIN;
	return Py_BuildValue("i", idle_data.ret);
}



static gboolean main_context_autodisplay_from_thread (gpointer user_data){
        IDLE_from_thread_data *idle_data = (IDLE_from_thread_data *) user_data;
        // NOT THREAD SAFE GUI OPERATION TRIGGER HERE
        main_get_gapp()->enter_thread_safe_no_gui_mode();
        main_get_gapp()->xsm->ActiveScan->auto_display();
        main_get_gapp()->exit_thread_safe_no_gui_mode();
        
        UNSET_WAIT_JOIN_MAIN;
        return G_SOURCE_REMOVE;
}


static PyObject* remote_autodisplay(PyObject *self, PyObject *args)
{
	PI_DEBUG(DBG_L2, "pyremote: Autodisplay");
        if (!main_get_gapp()->xsm->ActiveScan)
                return Py_BuildValue("i", -1);

        IDLE_from_thread_data idle_data;
        idle_data.wait_join = true;
        g_idle_add (main_context_autodisplay_from_thread, (gpointer)&idle_data);
        WAIT_JOIN_MAIN;
        return Py_BuildValue("i", 0);
}

static PyObject* remote_chfname(PyObject *self, PyObject *args)
{
	PI_DEBUG(DBG_L2, "pyremote: Chfname ");
	long channel = 0;
	if (!PyArg_ParseTuple(args, "l", &channel))
		return Py_BuildValue("i", -1);
        int ch=channel;
        if (ch >= 100) ch -= 100;
        if (gapp->xsm->GetScanChannel(ch)){
                const gchar *tmp = gapp->xsm->GetScanChannel (ch)->storage_manager.get_filename();
                if (channel >= 100)
                        return Py_BuildValue ("s", tmp ? tmp : gapp->xsm->GetScanChannel (ch)->data.ui.originalname);
                else
                        return Py_BuildValue ("s", tmp ? tmp : gapp->xsm->GetScanChannel (ch)->data.ui.name);
        } else
                return Py_BuildValue ("s", "EE: invalid channel");
}


// gxsm.chinfo (ch): read-only channel setup as the Channel Selector shows it (mode, view, scan direction,
// AS = autosave flag, HwI data source of the channel, scan title, file name). ch = -1 returns a list of all channels.
static PyObject* chinfo_dict (int ch)
{
        static const char *mode_names[] = { "Null", "Off", "Active", "On", "Math", "X" };
        static const char *view_names[] = { "No", "Grey 2D", "Surface 3D", "Profile" };
        static const char *sdir_names[] = { "->", "<-", "2>", "<2" };
        Surface *xsm = main_get_gapp()->xsm;
        if (!xsm || ch < 0 || ch >= MAX_CHANNELS)
                return Py_BuildValue ("{s:i,s:s}", "ch", ch, "error", "invalid channel");

        int mode  = xsm->ChannelMode[ch];
        int smode = xsm->ChannelScanMode[ch];
        int view  = xsm->ChannelView[ch];
        int sdir  = xsm->ChannelScanDir[ch];
        const char *mode_name = (mode >= 0 && mode < ID_CH_M_LAST) ? mode_names[mode] : "Source";

        // HwI data source assigned to this channel: scan mode ids >= ID_CH_M_LAST are data sources at position id - ID_CH_M_LAST
        int amode = smode < 0 ? -smode : smode;
        if (amode < ID_CH_M_LAST && mode >= ID_CH_M_LAST)
                amode = mode;
        Data_Source *ds = NULL;
        if (amode >= ID_CH_M_LAST && main_get_gapp()->channelselector)
                ds = main_get_gapp()->channelselector->find_data_source_by_position (amode - ID_CH_M_LAST);

        Scan *sc = xsm->GetScanChannel (ch);
        const gchar *title = sc ? sc->data.ui.name : NULL;
        const gchar *fname = sc ? sc->storage_manager.get_filename () : NULL;
        const gchar *zunit = (sc && sc->data.Zunit) ? sc->data.Zunit->Symbol () : NULL;
        gchar *mask = ds ? g_strdup_printf ("%016llx", (unsigned long long) ds->source_mask) : NULL;

        PyObject *d = Py_BuildValue ("{s:i,s:i,s:s,s:i,s:s,s:i,s:s,s:i,s:i,s:i,s:i,s:i,s:s,s:s,s:s,s:s,s:s,s:s,s:s}",
                                     "ch", ch,
                                     "mode_id", mode, "mode", mode_name,
                                     "view_id", view, "view", (view >= 0 && view < ID_CH_V_LAST) ? view_names[view] : "?",
                                     "sdir_id", sdir, "dir", (sdir >= 0 && sdir < ID_CH_D_LAST) ? sdir_names[sdir] : "?",
                                     "as", xsm->GetChannelASflg (ch),
                                     "active", ch == xsm->ActiveChannel ? 1 : 0,
                                     "master", ch == xsm->MasterChannel ? 1 : 0,
                                     "has_scan", sc ? 1 : 0,
                                     "source_pos", ds ? ds->position : -1,
                                     "source", ds && ds->Sname ? ds->Sname : "",
                                     "source_label", ds && ds->Slabel ? ds->Slabel : "",
                                     "source_unit", ds && ds->SunitID ? ds->SunitID : "",
                                     "source_mask", mask ? mask : "",
                                     "title", title ? title : "",
                                     "z_unit", zunit ? zunit : "",
                                     "filename", fname ? fname : "");
        g_free (mask);
        return d;
}

static PyObject* remote_chinfo(PyObject *self, PyObject *args)
{
	PI_DEBUG(DBG_L2, "pyremote: chinfo ");
	long channel = -1;
	if (!PyArg_ParseTuple(args, "|l", &channel))
		return Py_BuildValue("i", -1);
        if (channel >= 0)
                return chinfo_dict ((int)channel);
        int n = main_get_gapp()->channelselector ? main_get_gapp()->channelselector->get_number_of_channels () : MAX_CHANNELS;
        if (n > MAX_CHANNELS) n = MAX_CHANNELS;
        PyObject *l = PyList_New (0);
        for (int ch=0; ch < n; ++ch){
                PyObject *d = chinfo_dict (ch);
                PyList_Append (l, d);
                Py_DECREF (d);
        }
        return l;
}


static gboolean main_context_chmodea_from_thread (gpointer user_data){
        IDLE_from_thread_data *idle_data = (IDLE_from_thread_data *) user_data;
        // NOT THREAD SAFE GUI OPERATION TRIGGER HERE
	long channel = 0;
        idle_data->ret = -1;
        
	if (!PyArg_ParseTuple(idle_data->args, "l", &channel)){
                UNSET_WAIT_JOIN_MAIN;
                return G_SOURCE_REMOVE;
        }
        main_get_gapp()->xsm->ActivateChannel ((int)channel);
        idle_data->ret = 0;

        UNSET_WAIT_JOIN_MAIN;
        return G_SOURCE_REMOVE;
}

static PyObject* remote_chmodea(PyObject *self, PyObject *args)
{
	PI_DEBUG(DBG_L2, "pyremote: Chmode a ");
        IDLE_from_thread_data idle_data;
        idle_data.self = self;
        idle_data.args = args;
        idle_data.wait_join = true;
        g_idle_add (main_context_chmodea_from_thread, (gpointer)&idle_data);
        WAIT_JOIN_MAIN;
	return Py_BuildValue("i", idle_data.ret);
}

static gboolean main_context_chmodex_from_thread (gpointer user_data){
        IDLE_from_thread_data *idle_data = (IDLE_from_thread_data *) user_data;
        // NOT THREAD SAFE GUI OPERATION TRIGGER HERE
	long channel = 0;
        idle_data->ret = -1;
        
	if (!PyArg_ParseTuple(idle_data->args, "l", &channel)){
                UNSET_WAIT_JOIN_MAIN;
                return G_SOURCE_REMOVE;
        }
        main_get_gapp()->xsm->SetMode ((int)channel, ID_CH_M_X);
        idle_data->ret = 0;

        UNSET_WAIT_JOIN_MAIN;
        return G_SOURCE_REMOVE;
}

static PyObject* remote_chmodex(PyObject *self, PyObject *args)
{
	PI_DEBUG(DBG_L2, "pyremote: Chmode x ");
        IDLE_from_thread_data idle_data;
        idle_data.self = self;
        idle_data.args = args;
        idle_data.wait_join = true;
        g_idle_add (main_context_chmodex_from_thread, (gpointer)&idle_data);
        WAIT_JOIN_MAIN;
	return Py_BuildValue("i", idle_data.ret);
}

static gboolean main_context_chmodem_from_thread (gpointer user_data){
        IDLE_from_thread_data *idle_data = (IDLE_from_thread_data *) user_data;
        // NOT THREAD SAFE GUI OPERATION TRIGGER HERE
	long channel = 0;
        idle_data->ret = -1;
        
	if (!PyArg_ParseTuple(idle_data->args, "l", &channel)){
                UNSET_WAIT_JOIN_MAIN;
                return G_SOURCE_REMOVE;
        }
        main_get_gapp()->xsm->SetMode ((int)channel, ID_CH_M_MATH);
        idle_data->ret = 0;

        UNSET_WAIT_JOIN_MAIN;
        return G_SOURCE_REMOVE;
}

static PyObject* remote_chmodem(PyObject *self, PyObject *args)
{
	PI_DEBUG(DBG_L2, "pyremote: Chmode m ");
        IDLE_from_thread_data idle_data;
        idle_data.self = self;
        idle_data.args = args;
        idle_data.wait_join = true;
        g_idle_add (main_context_chmodem_from_thread, (gpointer)&idle_data);
        WAIT_JOIN_MAIN;
	return Py_BuildValue("i", idle_data.ret);
}

static gboolean main_context_chmoden_from_thread (gpointer user_data){
        IDLE_from_thread_data *idle_data = (IDLE_from_thread_data *) user_data;
        // NOT THREAD SAFE GUI OPERATION TRIGGER HERE
	long channel = 0;
        long mode = 0;
        idle_data->ret = -1;

        if (!PyArg_ParseTuple(idle_data->args, "ll", &channel, &mode)){
                UNSET_WAIT_JOIN_MAIN;
                return G_SOURCE_REMOVE;
        }
        idle_data->ret = 0;
        main_get_gapp()->xsm->SetMode ((int)channel, ID_CH_M_X+mode);
        UNSET_WAIT_JOIN_MAIN;
        return G_SOURCE_REMOVE;
}

static PyObject* remote_chmoden(PyObject *self, PyObject *args)
{
	PI_DEBUG(DBG_L2, "pyremote: Chmode n ");
        IDLE_from_thread_data idle_data;
        idle_data.self = self;
        idle_data.args = args;
        idle_data.wait_join = true;
        g_idle_add (main_context_chmoden_from_thread, (gpointer)&idle_data);
        WAIT_JOIN_MAIN;
	return Py_BuildValue("i", idle_data.ret);
}

static PyObject* remote_chmodeno(PyObject *self, PyObject *args)
{
	PI_DEBUG(DBG_L2, "pyremote: Chmode no -- not available");
	return Py_BuildValue("i", 0);
#if 0 // not thread safe, may trigger GUI / dialog 
	long channel = 0;
	if (!PyArg_ParseTuple(args, "l", &channel))
		return Py_BuildValue("i", -1);
	return Py_BuildValue ("i",main_get_gapp()->xsm->SetView ((int)channel, ID_CH_V_NO));
#endif
}

static PyObject* remote_chview1d(PyObject *self, PyObject *args)
{
	PI_DEBUG(DBG_L2, "pyremote: Chmode 1d -- not available");
	return Py_BuildValue("i", 0);
#if 0 // not thread safe, may trigger GUI / dialog 
	PI_DEBUG(DBG_L2, "pyremote: Chview 1d.");
	long channel = 0;
	if (!PyArg_ParseTuple(args, "l", &channel))
		return Py_BuildValue("i", -1);
	return Py_BuildValue ("i",main_get_gapp()->xsm->SetView (channel, ID_CH_V_PROFILE));
#endif
}

static PyObject* remote_chview2d(PyObject *self, PyObject *args)
{
	PI_DEBUG(DBG_L2, "pyremote: Chview 2d -- not avialable");
	return Py_BuildValue("i", 0);
#if 0 // not thread safe, may trigger GUI / dialog 
	long channel = 0;
	if (!PyArg_ParseTuple(args, "l", &channel))
		return Py_BuildValue("i", -1);
	return Py_BuildValue ("i",main_get_gapp()->xsm->SetView ((int)channel, ID_CH_V_GREY));
#endif
}

static PyObject* remote_chview3d(PyObject *self, PyObject *args)
{
	PI_DEBUG(DBG_L2, "pyremote: Chview 3d -- not available");
	return Py_BuildValue("i", 0);
#if 0 // not thread safe, may trigger GUI / dialog 
	long channel = 0;
	if (!PyArg_ParseTuple(args, "l", &channel))
		return Py_BuildValue("i", -1);
	return Py_BuildValue ("i",main_get_gapp()->xsm->SetView ((int)channel, ID_CH_V_SURFACE));
#endif
}

static gboolean main_context_setvm_from_thread (gpointer user_data){
        IDLE_from_thread_data *idle_data = (IDLE_from_thread_data *) user_data;
        // NOT THREAD SAFE GUI OPERATION TRIGGER HERE
	main_get_gapp()->xsm->SetVM (idle_data->ret);
        idle_data->ret = 0;
        UNSET_WAIT_JOIN_MAIN;
        return G_SOURCE_REMOVE;
}


static PyObject* remote_quick(PyObject *self, PyObject *args)
{
	PI_DEBUG(DBG_L2, "pyremote: Quick");
        IDLE_from_thread_data idle_data;
        idle_data.self = self;
        idle_data.args = args;
        idle_data.ret = SCAN_V_QUICK; // mode here
        idle_data.wait_join = true;
        g_idle_add (main_context_setvm_from_thread, (gpointer)&idle_data);
        WAIT_JOIN_MAIN;
	return Py_BuildValue("i", idle_data.ret);
}

static PyObject* remote_direct(PyObject *self, PyObject *args)
{
	PI_DEBUG(DBG_L2, "pyremote: Direkt");
        IDLE_from_thread_data idle_data;
        idle_data.self = self;
        idle_data.args = args;
        idle_data.ret = SCAN_V_DIRECT; // mode here
        idle_data.wait_join = true;
        g_idle_add (main_context_setvm_from_thread, (gpointer)&idle_data);
        WAIT_JOIN_MAIN;
	return Py_BuildValue("i", idle_data.ret);
}

static PyObject* remote_log(PyObject *self, PyObject *args)
{
	PI_DEBUG(DBG_L2, "pyremote: Log");
        IDLE_from_thread_data idle_data;
        idle_data.self = self;
        idle_data.args = args;
        idle_data.ret = SCAN_V_LOG; // mode here
        idle_data.wait_join = true;
        g_idle_add (main_context_setvm_from_thread, (gpointer)&idle_data);
        WAIT_JOIN_MAIN;
	return Py_BuildValue("i", idle_data.ret);
}

static gboolean main_context_math_crop_from_thread (gpointer user_data){
        IDLE_from_thread_data *idle_data = (IDLE_from_thread_data *) user_data;
        // NOT THREAD SAFE GUI OPERATION TRIGGER HERE
	long chsrc = 0;
	long chdst = 1;
        idle_data->ret = -1;

	if (!PyArg_ParseTuple(idle_data->args, "ll", &chsrc, &chdst)){
                UNSET_WAIT_JOIN_MAIN;
                return G_SOURCE_REMOVE;
        }

        if (!main_get_gapp()->xsm->GetScanChannel (chdst))
                main_get_gapp()->xsm->ActivateChannel (chdst);

        if (chsrc != chdst && main_get_gapp()->xsm->GetScanChannel(chsrc) && main_get_gapp()->xsm->GetScanChannel(chdst)){
                if (CropScan (main_get_gapp()->xsm->GetScanChannel (chsrc), main_get_gapp()->xsm->GetScanChannel (chdst)) == MATH_OK)
                    idle_data->ret = 0;

                main_get_gapp()->enter_thread_safe_no_gui_mode();
                main_get_gapp()->xsm->ActivateChannel (chdst);
                main_get_gapp()->xsm->ActiveScan->auto_display();
                main_get_gapp()->exit_thread_safe_no_gui_mode();
        }
        
        UNSET_WAIT_JOIN_MAIN;
        return G_SOURCE_REMOVE;
}

static PyObject* remote_crop(PyObject *self, PyObject *args)
{
	PI_DEBUG(DBG_L2, "pyremote: Crop");
        IDLE_from_thread_data idle_data;
        idle_data.self = self;
        idle_data.args = args;
        idle_data.wait_join = true;
        g_idle_add (main_context_math_crop_from_thread, (gpointer)&idle_data);
        WAIT_JOIN_MAIN;
	return Py_BuildValue("i", idle_data.ret);
}



///////////////////////////////////////////////////////////////
// BLOCK V
// unitbz .   DONE
// unitvolt .  DONE
// unitev .  DONE
// units .  DONE
///////////////////////////////////////////////////////////////

static PyObject* remote_unitbz(PyObject *self, PyObject *args)
{
	PI_DEBUG(DBG_L2, "pyremote: unitbz");
	main_get_gapp()->xsm->SetModeFlg(MODE_BZUNIT);
	main_get_gapp()->xsm->ClrModeFlg(MODE_VOLTUNIT);
	return Py_BuildValue("i", 0);
}
static PyObject* remote_unitvolt(PyObject *self, PyObject *args)
{
	PI_DEBUG(DBG_L2, "pyremote: unitvolt");
	main_get_gapp()->xsm->SetModeFlg(MODE_VOLTUNIT);
	main_get_gapp()->xsm->ClrModeFlg(MODE_BZUNIT);
	return Py_BuildValue("i", 0);
}
static PyObject* remote_unitev(PyObject *self, PyObject *args)
{
	PI_DEBUG(DBG_L2, "pyremote: unitev");
	main_get_gapp()->xsm->SetModeFlg(MODE_ENERGY_EV);
	main_get_gapp()->xsm->ClrModeFlg(MODE_ENERGY_S);
	return Py_BuildValue("i", 0);
}
static PyObject* remote_units(PyObject *self, PyObject *args)
{
	PI_DEBUG(DBG_L2, "pyremote: units");
	main_get_gapp()->xsm->SetModeFlg(MODE_ENERGY_S);
	main_get_gapp()->xsm->ClrModeFlg(MODE_ENERGY_EV);
	return Py_BuildValue("i", 0);
}

///////////////////////////////////////////////////////////////
// BLOCK VI
// echo S      DONE
// logev S      DONE
// da0 X      DONE, commented out
// signal S      DONE
// more actions by plugins S  NYI
///////////////////////////////////////////////////////////////

static PyObject* remote_echo(PyObject *self, PyObject *args)
{

	PI_DEBUG(DBG_L2, "pyremote: Echo.");
	gchar* line1;
	if (!PyArg_ParseTuple(args, "s", &line1))
		return Py_BuildValue("i", -1);
	/*Change the Debuglevel to: print always.*/
        g_message ("%s", line1);
	return Py_BuildValue("i", 0);
}


static gboolean main_context_logev_from_thread (gpointer user_data){
        IDLE_from_thread_data *idle_data = (IDLE_from_thread_data *) user_data;
        // NOT THREAD SAFE GUI OPERATION TRIGGER HERE
	gchar* zeile;
	if (!PyArg_ParseTuple(idle_data->args, "s", &zeile)){
                idle_data->ret = -1;
                UNSET_WAIT_JOIN_MAIN;
                return G_SOURCE_REMOVE;
        }
	if(zeile){
		main_get_gapp()->monitorcontrol->LogEvent((char *)"RemoteLogEv", zeile);
	}else{
		main_get_gapp()->monitorcontrol->LogEvent((char *)"RemoteLogEv", (char *)"--");
	}
        idle_data->ret = 0;
        UNSET_WAIT_JOIN_MAIN;
        return G_SOURCE_REMOVE;
}

static PyObject* remote_logev(PyObject *self, PyObject *args)
{
	PI_DEBUG(DBG_L2, "pyremote: Log ev.");
        IDLE_from_thread_data idle_data;
        idle_data.self = self;
        idle_data.args = args;
        idle_data.ret = SCAN_V_LOG; // mode here
        idle_data.wait_join = true;
        g_idle_add (main_context_logev_from_thread, (gpointer)&idle_data);
        WAIT_JOIN_MAIN;
	return Py_BuildValue("i", idle_data.ret);
}


static gboolean main_context_progress_info_from_thread (gpointer user_data){
        IDLE_from_thread_data *idle_data = (IDLE_from_thread_data *) user_data;
        // NOT THREAD SAFE GUI OPERATION TRIGGER HERE
        double d;
	gchar* info;
        idle_data->ret = -1;

	if (!PyArg_ParseTuple(idle_data->args, "sd", &info, &d)){
                UNSET_WAIT_JOIN_MAIN;
                return G_SOURCE_REMOVE;
        }

	if(info){
                if (d < 0.)
                        main_get_gapp()->progress_info_new (info, 1);
                else {
                        main_get_gapp()->progress_info_set_bar_fraction (d, 1);
                        main_get_gapp()->progress_info_set_bar_text (info, 1);
                }
                if (d > 1.){
                       main_get_gapp()->progress_info_close ();
                }
                idle_data->ret = 0;
	}
        
        UNSET_WAIT_JOIN_MAIN;
        return G_SOURCE_REMOVE;
}

static PyObject* remote_progress_info(PyObject *self, PyObject *args)
{
	PI_DEBUG(DBG_L2, "pyremote: progress_info");
        IDLE_from_thread_data idle_data;
        idle_data.self = self;
        idle_data.args = args;
        idle_data.wait_join = true;
        g_idle_add (main_context_progress_info_from_thread, (gpointer)&idle_data);
        WAIT_JOIN_MAIN;
	return Py_BuildValue("i", idle_data.ret);
}


static gboolean main_context_add_layer_information_from_thread (gpointer user_data){
        IDLE_from_thread_data *idle_data = (IDLE_from_thread_data *) user_data;
        // NOT THREAD SAFE GUI OPERATION TRIGGER HERE
	gchar* info;
	long layer = 0;

	if (!PyArg_ParseTuple(idle_data->args, "sl", &info, &layer)){
                idle_data->ret = -1;
                UNSET_WAIT_JOIN_MAIN;
                return G_SOURCE_REMOVE;
        }

        PI_DEBUG(DBG_L2, info << " to layer info, lv=" << layer );
        if (main_get_gapp()->xsm->ActiveScan)
                if(info && layer>=0 && layer<main_get_gapp()->xsm->GetActiveScan() -> mem2d->GetNv())
                       main_get_gapp()->xsm->GetActiveScan() -> mem2d->add_layer_information ((int)layer, new LayerInformation (info));

        idle_data->ret = 0;
        UNSET_WAIT_JOIN_MAIN;
        return G_SOURCE_REMOVE;
}

static PyObject* remote_add_layer_information(PyObject *self, PyObject *args)
{
	PI_DEBUG(DBG_L2, "pyremote: add_layer_information to active scan channel");
        IDLE_from_thread_data idle_data;
        idle_data.self = self;
        idle_data.args = args;
        idle_data.wait_join = true;
        g_idle_add (main_context_add_layer_information_from_thread, (gpointer)&idle_data);
        WAIT_JOIN_MAIN;
	return Py_BuildValue("i", idle_data.ret);
}

static PyObject* remote_da0(PyObject *self, PyObject *args)
{

	PI_DEBUG(DBG_L2, "pyremote: da0 ");
	double channel = 0;
	if (!PyArg_ParseTuple(args, "d", &channel))
		return Py_BuildValue("i", -1);
	if (channel){
		PI_DEBUG(DBG_L2, "Commented out.");
		//main_get_gapp()->xsm->hardware->SetAnalog("da-name", channel);
	}
	return Py_BuildValue("i", 0);
}


static gboolean main_context_signal_emit_from_thread (gpointer user_data){
        IDLE_from_thread_data *idle_data = (IDLE_from_thread_data *) user_data;
        // NOT THREAD SAFE GUI OPERATION TRIGGER HERE
	gchar *action;
        idle_data->ret = -1;

	if (!PyArg_ParseTuple(idle_data->args, "s", &action)){
                UNSET_WAIT_JOIN_MAIN;
                return G_SOURCE_REMOVE;
        }

	PI_DEBUG_GM (DBG_L2, "pyremote::remote_signal_emit (calling g_action_group_activate_action): %s", action);

        GActionMap *gm = G_ACTION_MAP (g_application_get_default ());
        //        g_message ("pyremote::remote_signal_emit get g_action_map: %s", gm ? "OK":"??");

        GAction *ga = g_action_map_lookup_action (gm, action);
        //        GAction *ga = g_action_map_lookup_action (G_ACTION_MAP (main_get_gapp()->getApp ()), action);
        //	g_message ("pyremote::remote_signal_emit g_action_map_lookup_action: %s -> %s", action, ga?"OK":"??");

        if (ga){
                g_action_activate (ga, NULL);
                idle_data->ret = 0;
        } else {
                PI_DEBUG_GP_WARNING (DBG_L2, "==> action unknown: %s", action);
        }

        UNSET_WAIT_JOIN_MAIN;
        return G_SOURCE_REMOVE;
}

static PyObject* remote_signal_emit(PyObject *self, PyObject *args)
{
        IDLE_from_thread_data idle_data;
        idle_data.self = self;
        idle_data.args = args;
        idle_data.wait_join = true;
        g_idle_add (main_context_signal_emit_from_thread, (gpointer)&idle_data);
        WAIT_JOIN_MAIN;
	return Py_BuildValue("i", idle_data.ret);
}

#if 0
/* Taken from somewhere*/
static gboolean busy_sleep;
gint ret_false(gpointer r)
{
        // FIX-ME GTK4 ??? what is it at all
	//gtk_main_quit();
        *((int *)r) = FALSE;
	return FALSE;
}

void sleep_ms(int ms)
{
	if (busy_sleep) return;          /* Don't allow more than 1 sleep_ms */
	busy_sleep=TRUE;
        int wait=TRUE;
	g_timeout_add(ms,(GSourceFunc)ret_false, &wait); /* Start time-out function*/
        while (wait)
                while(g_main_context_pending (NULL)) g_main_context_iteration (NULL, FALSE);

        //gtk_main();                             /* wait */
	busy_sleep=FALSE;
}
#endif

static PyObject* remote_sleep(PyObject *self, PyObject *args)
{
	PI_DEBUG(DBG_L2, "pyremote: Sleep ");
	double d;
	if (!PyArg_ParseTuple(args, "d", &d))
		return Py_BuildValue("i", -1);
	if (d>0.){ // d in 1/10s
                g_usleep ((useconds_t)round(d*1e5)); // now in a thread and can simply sleep here!
		// sleep_ms((int)(round(d*100)));
	}
	return Py_BuildValue("i", 0);
}


static gboolean main_context_set_sc_label_from_thread (gpointer user_data){
        IDLE_from_thread_data *idle_data = (IDLE_from_thread_data *) user_data;
	gchar *id, *label;

	if (!PyArg_ParseTuple(idle_data->args, "ss", &id, &label)){
                UNSET_WAIT_JOIN_MAIN;
                return G_SOURCE_REMOVE;
        }
        if (py_gxsm_remote_console)
                py_gxsm_remote_console->set_sc_label (id, label);
        
        UNSET_WAIT_JOIN_MAIN;
        return G_SOURCE_REMOVE;
}

static PyObject* remote_set_sc_label(PyObject *self, PyObject *args)
{
        IDLE_from_thread_data idle_data;
        idle_data.self = self;
        idle_data.args = args;
        idle_data.wait_join = true;
        g_idle_add (main_context_set_sc_label_from_thread, (gpointer)&idle_data);
        WAIT_JOIN_MAIN;
	return Py_BuildValue("i", idle_data.ret);
}

///////////////////////////////////////////////////////////
/*
PyMethodDef
Structure used to describe a method of an extension type. This structure has four fields:

Field	C Type	Meaning
ml_name	char *	name of the method
ml_meth	PyCFunction	pointer to the C implementation
ml_flags	int	flag bits indicating how the call should be constructed
ml_doc	char *	points to the contents of the docstring
*/

static PyMethodDef GxsmPyMethods[] = {
	// BLOCK I
	{"help", remote_help, METH_VARARGS, "List Gxsm methods: print gxsm.help ()"},
	{"set", remote_set, METH_VARARGS, "Set Gxsm entry value, see list_refnames: gxsm.set ('refname','value as string')"},
	{"get", remote_get, METH_VARARGS, "Get Gxsm entry as value, see list_refnames. gxsm.get ('refname')"},
	{"gets", remote_gets, METH_VARARGS, "Get Gxsm entry as string. gxsm.gets ('refname')"},
	{"list_refnames", remote_listr, METH_VARARGS, "List all available Gxsm entry refnames (Better: pointer hover over Gxsm-Entry to see tooltip with ref-name). print gxsm.list_refnames ()"},
	{"action", remote_action, METH_VARARGS, "Trigger Gxsm action (menu action or button signal), see list_actions: gxsm.action('action')"},
	{"list_actions", remote_lista, METH_VARARGS, "List all available Gxsm actions (Better: pointer hover over Gxsm-Button to see tooltip with action-name): print gxsm.list_actions ()"},
	{"rtquery", remote_rtquery, METH_VARARGS, "Gxsm hardware Real-Time-Query: svec[3] = gxsm.rtquery('X|Y|Z|xy|zxy|o|f|s|i|U') "},
        {"y_current", remote_y_current, METH_VARARGS, "RTQuery Current Scanline."},
	{"moveto_scan_xy", remote_moveto_scan_xy, METH_VARARGS, "Set tip position to Scan-XY: gxsm.moveto_scan_xy (x,y)"},

	// BLOCK II
	{"createscan", remote_createscan, METH_VARARGS, "Create Scan int: gxsm.createscan (ch,nx,ny,nv pixels, rx,ry in A, array.array('l', [...]), append)"},
	{"createscanf", remote_createscanf, METH_VARARGS, "Create Scan float: gxsm.createscan (ch,nx,ny,nv pixels, rx,ry in A, array.array('f', [...]), append)"},
	{"get_scan_unit", remote_get_scan_unit, METH_VARARGS, "Get Scan Unit: gxsm.get_scan_unit (ch,'X|Y|Z|L|T','returns: UnitId string','Label string')"},
	{"set_scan_unit", remote_set_scan_unit, METH_VARARGS, "Set Scan X,Y,Z,L Dim Unit: gxsm.set_scan_unit (ch,'X|Y|Z|L|T','UnitId string','Label string')"},
	{"set_scan_lookup", remote_set_scan_lookup, METH_VARARGS, "Set Scan Lookup for Dim: gxsm.set_scan_lookup (ch,'X|Y|L',start,end)"},
	//{"set_scan_lookup_i", remote_set_scan_llookup, METH_VARARGS, "Set Scan Lookup for Dim: gxsm.set_scan_lookup_i (ch,'X|Y|L',start,end)"},

	{"get_geometry", remote_getgeometry, METH_VARARGS, "Get Scan Geometry: [rx,ry,x0,y0,alpha]=gxsm.get_geometry (ch)"},
	{"get_differentials", remote_getdifferentials, METH_VARARGS, "Get Scan Scaling: [dx,dy,dz,dl]=gxsm.get_differentials (ch)"},
	{"get_dimensions", remote_getdimensions, METH_VARARGS, "Get Scan Dimensions: [nx,ny,nv,nt]=gxsm.get_dimensions (ch)"},
	{"get_instrument_gains", remote_get_instrument_gains, METH_VARARGS, "Get all current instrument gain settings: [{VX:, ...}]=gxsm.get_instrument_gains ()"},
	{"get_data_pkt", remote_getdatapkt, METH_VARARGS, "Get Data Value at point: value=gxsm.get_data_pkt (ch, x, y, v, t)"},
	{"put_data_pkt", remote_putdatapkt, METH_VARARGS, "Put Data Value to point: gxsm.put_data_pkt (value, ch, x, y, v, t)"},
	{"get_slice", remote_getslice, METH_VARARGS, "Get Image Data Slice (Lines) from Scan in channel ch, yi ... yi+yn: [nx,ny,array]=gxsm.get_slice (ch, v, t, yi, yn)"},
	{"get_slice_v", remote_getslice_v, METH_VARARGS, "Get Image Data Slice in V at x (Lines) from Scan in channel ch, yi ... yi+yn: [nv,ny,array]=gxsm.get_slice_v (ch, x, t, yi, yn)"},
	{"get_probe_event", remote_getprobe_event, METH_VARARGS, "Get Probe Event Data from Scan in channel ch, nth: [sets, labels, units, position[x,y,ix,iy]]=gxsm.get_probe_event (ch, nth)  ** if nth>existing, returns #probe events, nth=-99: removes all events "},
	{"set_global_share_parameter", remote_set_global_share_parameter, METH_VARARGS, "Set Global Shared Parameter for Plugins, etc. in settings: gxsm.set_global_share_parameter (key, x)"},
	{"get_x_lookup", remote_get_x_lookup, METH_VARARGS, "Get Scan Data index to world mapping: x=gxsm.get_x_lookup (ch, i)"},
	{"get_y_lookup", remote_get_y_lookup, METH_VARARGS, "Get Scan Data index to world mapping: y=gxsm.get_y_lookup (ch, i)"},
	{"get_v_lookup", remote_get_v_lookup, METH_VARARGS, "Get Scan Data index to world mapping: v=gxsm.get_v_lookup (ch, i)"},
	{"set_x_lookup", remote_set_x_lookup, METH_VARARGS, "Set Scan Data index to world mapping: x=gxsm.get_x_lookup (ch, i, v)"},
	{"set_y_lookup", remote_set_y_lookup, METH_VARARGS, "Set Scan Data index to world mapping: y=gxsm.get_y_lookup (ch, i, v)"},
	{"set_v_lookup", remote_set_v_lookup, METH_VARARGS, "Set Scan Data index to world mapping: v=gxsm.get_v_lookup (ch, i, v)"},
	{"get_object", remote_getobject, METH_VARARGS, "Get Object Coordinates: [type, x,y,..]=gxsm.get_object (ch, n)"},
	{"add_marker_object", remote_addmobject, METH_VARARGS, "Put Marker/Rectangle Object at pixel coordinates or current tip pos (id='xy'|grp=-1, 'Rectangle[id]|grp=-2, 'Point[id]'): gxsm.add_marker_object (ch, label=str|'xy'|'Rectangle-id', mgrp=0..5|-1, x=ix,y=iy, size)"},
        {"marker_getobject_action", remote_getobject_action, METH_VARARGS, "Marker/Rectangle Object Action: gxsm.marker_getobject_action (ch, objnameid, action='REMOVE'|'REMOVE-ALL'|'GET_COORDS'|'SET-OFFSET')"},
	{"startscan", remote_startscan, METH_VARARGS, "Start Scan."},
	{"stopscan", remote_stopscan, METH_VARARGS, "Stop Scan."},
	{"waitscan", remote_waitscan, METH_VARARGS, "Wait Scan. ret=gxsm.waitscan(blocking=true). ret=-1: no scan in progress, else current line index."},
	{"scaninit", remote_scaninit, METH_VARARGS, "Scaninit."},
	{"scanupdate", remote_scanupdate, METH_VARARGS, "Scanupdate."},
	{"scanylookup", remote_scanylookup, METH_VARARGS, "Scanylookup."},
	{"scanline", remote_scanline, METH_VARARGS, "Scan line."},

	// BLOCK III
	{"autosave", remote_autosave, METH_VARARGS, "Save: Auto Save Scans. gxsm.autosave (). Returns current scanline y index and file name(s) if scanning."},
	{"autoupdate", remote_autoupdate, METH_VARARGS, "Save: Auto Update Scans. gxsm.autoupdate (). Returns current scanline y index and file name(s) if scanning."},
	{"save", remote_save, METH_VARARGS, "Save: Auto Save Scans: gxsm.save ()"},
	{"saveas", remote_saveas, METH_VARARGS, "Save File As: gxsm.saveas (ch, 'path/fname.nc')"},
	{"load", remote_load, METH_VARARGS, "Load File: gxsm.load (ch, 'path/fname.nc')"},
	{"export", remote_export, METH_VARARGS, "Export scan: gxsm.export (ch, 'path/fname.nc')"},
	{"import", remote_import, METH_VARARGS, "Import scan: gxsm.import (ch, 'path/fname.nc')"},
	{"save_drawing", remote_save_drawing, METH_VARARGS, "Save Drawing to file: gxsm.save_drawing (ch, time, layer, 'path/fname.png|pdf|svg')"},
	{"screenshot_window", remote_screenshot_window, METH_VARARGS, "Save a PNG of a window's content (read-only, for the manual): ret = gxsm.screenshot_window ('window title regex', 'path/file.png' [, scale]); 0 ok, -1 args, -2 no visible window matches, -3 window has no size, -4 empty snapshot, -5 render failed, -6 PNG save failed"},
	{"list_windows", remote_list_windows, METH_VARARGS, "List the titles of all visible windows, one per line (read-only): titles = gxsm.list_windows ()"},

	// BLOCK IV
	{"set_view_indices", remote_set_view_indices, METH_VARARGS, "Set Ch view time and layer indices: gxsm.set_view_indices (ch, time, layer)"},
	{"autodisplay", remote_autodisplay, METH_VARARGS, "Autodisplay active channel: gxsm.autodisplay ()"},
	{"chfname", remote_chfname, METH_VARARGS, "Get Ch Filename: filename = gxsm.chfname (ch)"},
	{"chinfo", remote_chinfo, METH_VARARGS, "Get Ch setup (read-only): dict(ch, mode, view, dir, as=autosave flag, source=HwI signal name, source_label, source_unit, source_mask, title, z_unit, filename, ...) = gxsm.chinfo (ch); gxsm.chinfo () or chinfo (-1): list for all channels"},
	{"chmodea", remote_chmodea, METH_VARARGS, "Set Ch Mode to A: gxsm.chmodea (ch)"},
	{"chmodex", remote_chmodex, METH_VARARGS, "Set Ch Mode to X: gxsm.chmodex (ch)"},
	{"chmodem", remote_chmodem, METH_VARARGS, "Set Ch Mode to MATH: gxsm.chmodem (ch)"},
	{"chmoden", remote_chmoden, METH_VARARGS, "Set Ch Mode to Data Channel <X+N>: gxsm.chmoden (ch,n)"},
	{"chmodeno", remote_chmodeno, METH_VARARGS, "Set View Mode to No: gxsm.chmodeno (ch)"},
	{"chview1d", remote_chview1d, METH_VARARGS, "Set View Mode to 1D: gxsm.chmode1d (ch)"},
	{"chview2d", remote_chview2d, METH_VARARGS, "Set View Mode to 2D: gxsm.chmode2d (ch)"},
	{"chview3d", remote_chview3d, METH_VARARGS, "Set View Mode to 3D: gxsm.chmode3d (ch)"},
	{"quick", remote_quick, METH_VARARGS, "Quick."},
	{"direct", remote_direct, METH_VARARGS, "Direct."},
	{"log", remote_log, METH_VARARGS, "Log."},
	{"crop", remote_crop, METH_VARARGS, "Crop (ch-src, ch-dst)"},

	// BLOCK V
	{"unitbz", remote_unitbz, METH_VARARGS, "UnitBZ."},
	{"unitvolt", remote_unitvolt, METH_VARARGS, "UnitVolt."},
	{"unitev", remote_unitev, METH_VARARGS, "UniteV."},
	{"units", remote_units, METH_VARARGS, "UnitS."},

	// BLOCK VI
	{"echo", remote_echo, METH_VARARGS, "Echo string to terminal. gxsm.echo('hello gxsm to terminal') "},
	{"logev", remote_logev, METH_VARARGS, "Write string to Gxsm system log file and log monitor: gxsm.logev ('hello gxsm to logfile/monitor') "},
	{"progress", remote_progress_info, METH_VARARGS, "Show/update gxsm progress info. fraction<0 init, 0..1 progress, >1 close: gxsm.progress ('Calculating...', fraction) "},
	{"add_layerinformation", remote_add_layer_information, METH_VARARGS, "Add Layerinformation to active scan. gxsm.add_layerinformation('Text',ch)"}, 
	{"da0", remote_da0, METH_VARARGS, "Da0. -- N/A for SRanger"},
	{"signal_emit", remote_signal_emit, METH_VARARGS, "Action-String. "},
	{"sleep", remote_sleep, METH_VARARGS, "Sleep N/10s: gxsm.sleep (N) "},
	{"set_sc_label", remote_set_sc_label, METH_VARARGS, "Set PyRemote SC label: gxsm.set_sc_label (id [1..8],'value as string')"},

	{NULL, NULL, 0, NULL}
};

static PyObject* remote_help(PyObject *self, PyObject *args)
{
        gint entries;
	for (entries=0; GxsmPyMethods[entries].ml_name != NULL; entries++);
      
        PyObject *ret = PyTuple_New(entries);

        for (int n=0; n < entries; n++){
                gchar *tmp = g_strdup_printf ("gxsm.%s : %s", GxsmPyMethods[n].ml_name, GxsmPyMethods[n].ml_doc);
                PyTuple_SetItem(ret, n, PyUnicode_FromString (tmp)); // Add Refname and Doc to Return-list
                g_free (tmp);
        }
        return ret;
}



int ok_button_callback( GtkWidget *widget, gpointer data)
{
	//    cout << getpid() << endl;
	kill (getpid(), SIGINT);
	//    cout << "pressed" <<endl;
	return 0;
}

int Stop(void *);

void py_gxsm_console::start_console_thread (){
        if (console_thread)
                return;
        g_atomic_int_set (&console_thread_done, 0);
        console_thread = g_thread_new ("PyRunConsoleThread", py_gxsm_console::PyRunConsoleThread, NULL);
}

gboolean py_gxsm_console::shutdown_python (gint timeout_ms){
        g_atomic_int_set (&closing, 1);

        if (!console_thread){ // never started (e.g. -s new instance mode), nothing to wait for
                PI_DEBUG_GM (DBG_L2, "Pyremote Plugin: shutdown -- no python console thread running.");
                return TRUE;
        }

        // A running user script never returns to the console loop by itself -- ask python to abort it.
        // Py_AddPendingCall is safe to call without holding the GIL (the script thread may hold it).
        if (user_script_data.cmd && !g_atomic_int_get (&console_thread_done)){
                g_message ("Pyremote: user script still running at shutdown -- requesting script abort (KeyboardInterrupt).");
                Py_AddPendingCall (&Stop, NULL);
        }

        // Wait for the python thread to finish. Keep the main loop alive meanwhile:
        // script calls (gxsm.*) post idle jobs to the main thread and block until they are executed (WAIT_JOIN_MAIN).
        gint64 t_end = g_get_monotonic_time () + (gint64)timeout_ms * 1000;
        gint64 t_kick = g_get_monotonic_time () + 1000000;
        while (!g_atomic_int_get (&console_thread_done) && g_get_monotonic_time () < t_end){
                while (g_main_context_iteration (NULL, FALSE));
                g_usleep (DEFAULT_SLEEP_USECS);
                if (user_script_data.cmd && g_get_monotonic_time () > t_kick){ // repeat abort request, a script may catch one
                        Py_AddPendingCall (&Stop, NULL);
                        t_kick = g_get_monotonic_time () + 1000000;
                }
        }

        if (g_atomic_int_get (&console_thread_done)){
                g_thread_join (console_thread);
                console_thread = NULL;
                PI_DEBUG_GM (DBG_L2, "Pyremote Plugin: python console thread terminated.");
                return TRUE;
        }

        g_warning ("Pyremote: python console thread did not terminate within %d ms (script blocked?). Giving up waiting.", timeout_ms);
        return FALSE;
}

py_gxsm_console::~py_gxsm_console (){
        PI_DEBUG_GM(DBG_L2, "Pyremote Plugin: destructor.");
        // normally already done by pyremote_cleanup, no-op then
        if (!shutdown_python ())
                g_warning ("Pyremote: destroying console while python thread is still running.");
        PI_DEBUG_GM(DBG_L2, "Pyremote Plugin: destructor completed.");
}


/* Python strout/err redirection helper module */

static PyObject* redirection_stdoutredirect(PyObject *self, PyObject *args)
{
        const char *string;
        if(!PyArg_ParseTuple(args, "s", &string))
                return NULL;

        g_print ("%s", string);
        if (py_gxsm_remote_console)
                py_gxsm_remote_console->push_message_async (string);

        Py_INCREF(Py_None);
        return Py_None;
}

static PyMethodDef RedirectionMethods[] = {
                                           {"stdoutredirect", redirection_stdoutredirect, METH_VARARGS,
                                            "stdout redirection helper"},
                                           {NULL, NULL, 0, NULL}
};

static struct PyModuleDef redirection_module_def = {
                                       PyModuleDef_HEAD_INIT,
                                       "redirection",     /* m_name */
                                       "GXSM Python Console STDI Redirection Module",  /* m_doc */
                                       -1,                  /* m_size */
                                       RedirectionMethods,  /* m_methods */
                                       NULL,                /* m_reload */
                                       NULL,                /* m_traverse */
                                       NULL,                /* m_clear */
                                       NULL,                /* m_free */
};


static struct PyModuleDef gxsm_module_def = {
                                       PyModuleDef_HEAD_INIT,
                                       "gxsm",     /* m_name */
                                       "GXSM Python Remote Module",  /* m_doc */
                                       -1,                  /* m_size */
                                       GxsmPyMethods,       /* m_methods */
                                       NULL,                /* m_reload */
                                       NULL,                /* m_traverse */
                                       NULL,                /* m_clear */
                                       NULL,                /* m_free */
};

static PyObject* PyInit_Gxsm(void)
{
        PI_DEBUG_GM (DBG_L1, "** PyInit_Gxsm => PyModuleCreate gxsm\n");
        // g_print ("** PyInit_Gxsm => PyModuleCreate gxsm\n");
        return PyModule_Create (&gxsm_module_def);
}

static PyObject* PyInit_Redirection(void)
{
        PI_DEBUG_GM (DBG_L1, "** PyInit_Redirection => PyModuleCreate redirection\n");
        // g_print ("** PyInit_Redirection => PyModuleCreate redirection\n");
        return PyModule_Create (&redirection_module_def);
}


void py_gxsm_console::initialize(void)
{
	PI_DEBUG_GM (DBG_L1, "pyremote Plugin :: py_gxsm_console::initialize **");

	if (!Py_IsInitialized()) {
		PI_DEBUG_GM (DBG_L1, "** Initializing Python interpreter, loading gxsm module and stdout redirection helper **");
                PI_DEBUG_GM (DBG_L1, "pyremote Plugin :: initialize -- PyImport_Append");

                push_message_async (N_("\n\nChecking for Gxsm Python Venv. -- You can setup a Gxsm Python dedicated virtual environmnet if desired:\n to create run $python3 -m venv ~/.gxsm4/pyaction/GxsmPythonVenv"));
                // create using: $ python3 -m venv .gxsm4/pyaction/GxsmPythonVenv
                
                // Testing Venv use
                gchar* venv_path = g_strconcat (g_get_home_dir (), "/.gxsm4/pyaction/GxsmPythonVenv", NULL);
                gchar* venv_cfg  = g_strconcat (venv_path, "/pyvenv.cfg", NULL);
                gchar* venv_python  = g_strconcat (venv_path, "/bin/python", NULL);
                // create using: $ python3 -m venv .gxsm4/pyaction/GxsmPythonVenv
                if (g_file_test (venv_cfg, G_FILE_TEST_EXISTS))
                        if (g_file_test (venv_python, G_FILE_TEST_EXISTS)){
                                //wchar_t *wc = Py_DecodeLocale(const char *arg, size_t *size)
                                push_message_async (N_("\n\nINFO: Found Gxsm Python Venv. Using:"  ));
                                push_message_async (venv_python);
                                PyStatus status;
                                PyPreConfig preconfig;
                                PyPreConfig_InitPythonConfig(&preconfig);
                                preconfig.utf8_mode = 1;
                                status = Py_PreInitialize(&preconfig);
                                Py_SetProgramName(Py_DecodeLocale(venv_python, NULL));

                                //status = Py_InitializeFromConfig(&config);

                        }


                // g_print ("pyremote Plugin :: initialize -- PyImport_Append\n");
                PyImport_AppendInittab ("gxsm", &PyInit_Gxsm);
                PyImport_AppendInittab ("redirection", &PyInit_Redirection);

                PI_DEBUG_GM (DBG_L2, "pyremote Plugin :: initialize --  PyInitializeEx(0)");
                // g_print ("pyremote Plugin :: initialize -- PyInitializeEx(0)\n");
		// Do not register signal handlers -- i.e. do not "crash" gxsm on errors!
                push_message_async ("\nInitializing Python ...\n");
                Py_InitializeEx (0);

                if (_import_array() < 0) {
                        PI_DEBUG_GM (DBG_L1, "pyremote Plugin :: initialize -- ImportModule gxsm, import array failed.");
                        PyErr_Print(); PyErr_SetString(PyExc_ImportError, "numpy.core.multiarray failed to import");
                }
                
		PI_DEBUG_GM (DBG_L2, "pyremote Plugin :: initialize -- ImportModule gxsm");
                //##py_gxsm_module.module = PyImport_ImportModule("gxsm");
                PyImport_ImportModule("gxsm");
                PyImport_ImportModule("redirection");

                PI_DEBUG_GM (DBG_L2, "pyremote Plugin :: initialize -- AddModule main\n");
                // g_print ("pyremote Plugin :: initialize -- AddModule main\n");
		py_gxsm_module.main_module = PyImport_AddModule("__main__");
                
                push_message_async ("\nPython 4 Gxsm is ready.\n");

        } else {
		g_message ("Python interpreter already initialized.");
                push_message_async ("\nPython is initialzie.\n");
	}
}

//# PyObject* py_gxsm_console::run_string(const char *cmd, int type, PyObject *g, PyObject *l) {

PyObject* py_gxsm_console::run_string(const char *cmd, int type, PyObject *g,
                                      PyObject *l, py_gxsm_console *console){ 
        // This method assumes any Python C-API handling has been done before being
        // called (i.e. you have the GIL and are in a thread that Python is aware of).
        // Note: the console can be passed to push messages.
        if (console) {
                console->push_message_async ("\n<<< Starting Python. <<<\n");
                if (0){ // add verbose mode??
                        console->push_message_async ("\n<<< Running string in python. <<<\n");
                        console->push_message_async (cmd);
                }
        }

        PyErr_Clear(); // Clear any errors before running?
        PyObject *ret = PyRun_String(cmd, type, g, l);

        if (console) {
                console->push_message_async (ret ?
                                    "\n<<< Python interpreter finished processing string. <<<\n" :
                                    "\n<<< Python interpreter completed with Exception/Error. <<<\n");
                console->push_message_async (NULL); // terminate IDLE push task
        }

        if (!ret) {
                g_message ("Python interpreter completed with Exception/Error.");
                PyErr_Print();
        }
        
        return ret;
}


void py_gxsm_console::show_stderr(const gchar *str)
{
        GtkDialogFlags flags =  (GtkDialogFlags) (GTK_DIALOG_MODAL | GTK_DIALOG_DESTROY_WITH_PARENT);
        GtkWidget *dialog = gtk_dialog_new_with_buttons (N_("Python interpreter result"),
                                                         window,
                                                         flags,
                                                         _("_CLOSE"), GTK_RESPONSE_CLOSE,
                                                         NULL);

	GtkWidget *text = gtk_text_view_new ();
	GtkWidget *scroll = gtk_scrolled_window_new ();
	gtk_scrolled_window_set_child (GTK_SCROLLED_WINDOW (scroll), text);
	gtk_text_view_set_editable (GTK_TEXT_VIEW(text), FALSE);
	gtk_text_buffer_set_text (gtk_text_view_get_buffer(GTK_TEXT_VIEW(text)),
                                  str,
                                  -1);
        gtk_box_append (GTK_BOX (gtk_dialog_get_content_area (GTK_DIALOG (dialog))), scroll);

        gtk_widget_show (dialog);

        int response = GTK_RESPONSE_NONE;
        g_signal_connect (G_OBJECT (dialog), "response", G_CALLBACK (GnomeAppService::on_dialog_response_to_user_data), &response);
                        
        // FIX-ME GTK4 ??
        // wait here on response
        while (response == GTK_RESPONSE_NONE)
                while(g_main_context_pending (NULL)) g_main_context_iteration (NULL, FALSE);
}

void py_gxsm_console::initialize_stderr_redirect(PyObject *d)
{
        // new redirection of stdout/err capture
        Py_XDECREF (run_string ("import redirection\n"
                    "import sys\n"
                    "class StdoutCatcher:\n"
                    "    def write(self, stuff):\n"
                    "        redirection.stdoutredirect(stuff)\n"
                    "    def flush(self):\n"
                    "        redirection.stdoutredirect('\\n')\n"
                    "class StderrCatcher:\n"
                    "    def write(self, stuff):\n"
                    "        redirection.stdoutredirect(stuff)\n"
                    "    def flush(self):\n"
                    "        redirection.stdoutredirect('\\n')\n"
                    "sys.stdout = StdoutCatcher()\n"
                    "sys.stderr = StderrCatcher()\n",
                    Py_file_input,
                    d,
                    d, this)); //## run_string returns a new ref (or NULL)
}

PyObject *py_gxsm_console::create_environment(const gchar *filename) {
        PyObject *d, *plugin_filename;
        wchar_t *argv[1];
        argv[0] = NULL;
        
        PI_DEBUG_GM (DBG_L2, "py_gxsm_console::create_environment **");
        push_message_async ("Create Environment for:");
        push_message_async (filename);

        PI_DEBUG_GM (DBG_L2, "py_gxsm_console::create_environment ** DICT COPY");

        d = PyDict_Copy (PyModule_GetDict (py_gxsm_module.main_module));
        // set __file__ variable for clearer error reporting

        plugin_filename = Py_BuildValue("s", filename);
        PyDict_SetItemString(d, "__file__", plugin_filename);
        Py_XDECREF(plugin_filename); // SetItemString does not steal the reference
        PySys_SetArgv(0, argv);

        PI_DEBUG_GM(DBG_L2, "set up stderr redirection");
        initialize_stderr_redirect(d);

        if (d) {
                PI_DEBUG_GM(DBG_L2, "import gxsm module.");
                Py_XDECREF (run_string("import gxsm\n", Py_file_input, d, d, this));
        }

        return d;
}

void py_gxsm_console::destroy_environment(PyObject *d, bool clearGlobals) {
        PI_DEBUG_GM (DBG_L2, "py_gxsm_console::destroy_environment **");

        if (clearGlobals) {
                PyDict_Clear(d);
        }
        Py_DECREF(d);
}

void py_gxsm_console::clear_output(GtkButton *btn, gpointer user_data)
{
	py_gxsm_console *pygc = (py_gxsm_console *)user_data;
	GtkTextBuffer *console_buf;
	GtkTextIter start_iter, end_iter;
	GtkTextView *textview;

	textview = GTK_TEXT_VIEW (pygc->console_output);
	console_buf = gtk_text_view_get_buffer(textview);
	gtk_text_buffer_get_bounds(console_buf, &start_iter, &end_iter);
	gtk_text_buffer_delete(console_buf, &start_iter, &end_iter);
}


//##

int Stop(void *){
        PyErr_SetString (PyExc_KeyboardInterrupt, "Abort");
        return -1;  // Return <0 indicates exception/issue.
}

/*
 * killing the interpreter
 * see http://stackoverflow.com/questions/1420957/stopping-embedded-python
 * for possibly adding an exit flag.
 */
void py_gxsm_console::kill(GtkToggleButton *btn, gpointer user_data)
{
        py_gxsm_console *pygc = (py_gxsm_console *)user_data;

        if (pygc->user_script_data.cmd){ // User script running (or should be)
                pygc->append (N_("\n*** SCRIPT INTERRUPT REQUESTED: Setting PyErr SIGINT to abort script.\n"));
                PI_DEBUG_GM (DBG_L2,  "trying to interrup interpreter, sending SIGINT.");
                int r = Py_AddPendingCall(&Stop, NULL); // inject Stop routine
                if (r == -1) {
                        pygc->append("\nInterrupt request failed!\n");
                }

                // Try to force Stop() being called by calling CheckSignals().
                PyGILState_STATE gstate = PyGILState_Ensure ();
                PyErr_CheckSignals ();
                PyGILState_Release (gstate);

        } else {
                pygc->append (N_("\n*** SCRIPT INTERRUPT: No user script is currently running.\n"));
        }
}

// This is the 'main' Python interpreter thread, which runs user selected
// scripts and independent python commands fed from the console.
// Requested commands are read from py_gxsm_remote_console::user_script_data.
// If py_gxsm_remote_console::reset_user_script_data is true, we flush local
// data in Python.
gpointer py_gxsm_console::PyRunConsoleThread(gpointer user_data)
{
        // Note: user_data is NULL, since we can get what we need from our trusty
        // global py_gxsm_remote_console.

        // We save and restore the thread between Python calls, so any other
        // Python thread can use it.

        py_gxsm_console *pygc = py_gxsm_remote_console; //(py_gxsm_console *)user_data;
        PyRunThreadData *s = (PyRunThreadData*) &pygc->user_script_data;
        PI_DEBUG_GM (DBG_L2, "pyremote Plugin :: py_gxsm_console::PyConsoleThreadFunc");

        pygc->append("Console Thread Startup...");

        // Start up the console!
        pygc->initialize();

        // create new environment
        PyObject *d = NULL;
        PyThreadState *thread_state = PyEval_SaveThread();
        while( pygc && !g_atomic_int_get (&pygc->closing))  // Close when console is shut down...
        {
                // If run_data was set, run in python
                if( s->cmd )
                {
                        PyEval_RestoreThread (thread_state);
                        // Ensure we have our 'environment' as desired
                        if (d == NULL || pygc->reset_user_script_data) {
                                pygc->reset_user_script_data = false;
                                if (d != NULL)
                                        pygc->destroy_environment(d);
                                d = pygc->create_environment("__console__");
                                if (!d){
                                        thread_state = PyEval_SaveThread (); // release GIL again, restored below
                                        break;  // Exit on environment failure
                                }
                        }

                        // result is not used: release it (new ref, Py_None for file input)
                        Py_XDECREF (pygc->run_string(s->cmd, s->mode, d, d, pygc));
                        s->ret = NULL;
                        thread_state = PyEval_SaveThread ();

                        g_free (s->cmd);
                        s->cmd = NULL;
                        PI_DEBUG_GM (DBG_L2, "pyremote Plugin :: py_gxsm_console::PyConsoleThreadFunc PyRun completed");
                }
                g_usleep (DEFAULT_SLEEP_USECS);  // Hard-coded sleep time...
        }

        PI_DEBUG_GM(DBG_L2, "Pyremote Plugin: Python thread closing.");

        // give still running action script threads a moment to finish before finalizing the interpreter
        // (GIL is released here, main loop is kept alive by shutdown_python)
        for (int i=0; i<200 && pygc->action_script_running > 0; ++i)
                g_usleep (DEFAULT_SLEEP_USECS);
        if (pygc->action_script_running > 0)
                g_warning ("Pyremote: finalizing python while %d action script(s) still running.", pygc->action_script_running);

        // Destroy environment, close python interpreter.
        PyEval_RestoreThread (thread_state);
        if (d != NULL)
                pygc->destroy_environment(d, true);
        Py_FinalizeEx();

        PI_DEBUG_GM(DBG_L2, "Pyremote Plugin: Python thread ended..");

        g_atomic_int_set (&pygc->console_thread_done, 1);
        return NULL;
}

// This handles any action scripts that are requested. It is spawned
// as its own thread. Commands are read from the provided PyRunThreadData.
gpointer py_gxsm_console::PyRunActionScriptThread(gpointer user_data)
{
        PI_DEBUG_GM(DBG_L2, "Pyremote Plugin: Python action script thread starting.");
        py_gxsm_console *pygc = py_gxsm_remote_console;
        PyRunThreadData *s = (PyRunThreadData *)user_data;

        // Register this thread with the Python interpreter, and get the GIL.
        PyGILState_STATE gstate = PyGILState_Ensure ();

        // create new environment
        PyObject *d = NULL;
        gchar* script_name = g_strdup_printf ("action_script_%d",
                                              pygc->action_script_running);
        d = pygc->create_environment (script_name);
        if (d != NULL) {
                pygc->action_script_running++;
                // TODO: Do we want extra info to show up in console?
                // Note that all messages are passed to console currently
                // (via redirection_stdouredirect).
                Py_XDECREF (py_gxsm_console::run_string (s->cmd, s->mode, d, d,
                                                         pygc)); // result not used: release new ref
                --pygc->action_script_running;

                PI_DEBUG_GM(DBG_L2, "Pyremote Plugin: Python action script thread ending.");
        }

        // Clean-up
        if (d != NULL) {
                pygc->destroy_environment (d, pygc->restart_interpreter);
                pygc->restart_interpreter = false;
        }
        delete s;

        // Release the GIL and ... unregister this thread?
        PyGILState_Release (gstate);
        return NULL;
}

const gchar* py_gxsm_console::run_command (const gchar *cmd, int mode,
        bool reset_locals, bool reset_globals, bool run_as_action_script){
        if (!cmd) {
                g_warning("No command.");
                return NULL;
        }

        PyRunThreadData *run_data = &user_script_data;
        if (run_as_action_script)
                // New a struct; RunActionScriptThread will delete
                run_data = new PyRunThreadData ();

        if (!run_data->cmd){
                PI_DEBUG_GM (DBG_L2, "pyremote Plugin :: py_gxsm_console::run_command *** starting console IDLE message pop job.");
                run_data->cmd = g_strdup (cmd);
                run_data->mode = mode;
                run_data->ret  = NULL;

                if (reset_locals)
                        reset_user_script_data = true;
                if (reset_globals)
                        restart_interpreter = true;

                if (run_as_action_script)  // Spawn new thread
                        g_thread_new (NULL, PyRunActionScriptThread, run_data);
                return NULL;
        } else {
                return "Busy";
        }
}


void py_gxsm_console::append (const gchar *msg)
{
	if (!msg) return;
        GtkTextBuffer *text_buffer = gtk_text_view_get_buffer (GTK_TEXT_VIEW (console_output));
        GtkTextIter text_iter_end;
        gtk_text_buffer_get_end_iter (text_buffer, &text_iter_end);
        gtk_text_buffer_insert (text_buffer, &text_iter_end, msg, -1);
        gtk_text_view_scroll_to_mark (GTK_TEXT_VIEW (console_output),
                                      console_mark_end,
                                      0., FALSE, 0., 0.);
}

// simple parser to include script library.
// As this seams not possible with embedded python via "use ..." as gxsm.Fucntions() are not availble in external libraries.
// So this simple approach.
gchar *py_gxsm_console::pre_parse_script (const gchar *script, int *n_lines, int r){
        gchar *tmp;
        gchar *parsed_script = g_strdup_printf ("### parsed script. Level: %d\n", r);
        gchar **lines = NULL;
        gchar *to_parse = g_strdup (script);
        int i=0;
                
        // Max recursion = 10
        if (r > 10){
                gchar *message = g_strdup_printf("Pasing Error: Potential dead-loop of recursive inclusion detected:\n"
                                                 "Include Level > 10.\n"
                                                 );
                g_warning ("%s", message);
                append(message);
                main_get_gapp()->warning (message);
                g_free(message);

                g_free (parsed_script);
                return to_parse;
        }

        do {
                ++i;
                if (lines) g_strfreev (lines);
                lines = g_strsplit (to_parse, "\n", 2);
                g_free (to_parse);
                to_parse = NULL;
                //g_print ("%05d: %s\n", i, lines[0]);

                if (g_strrstr(lines[0], "#GXSM_USE_LIBRARY")){
                        gchar *a = g_strrstr(lines[0], "<");
                        gchar *b = g_strrstr(lines[0], ">");
                        if (a && b){
                                *b='\0';
                                gchar *name=a+1;
                                //g_print ("Including Library <%s>\n", name);
                                gchar *lib_script = get_gxsm_script (name);
                                if (lib_script){
                                        int n_included=0;
                                        gchar *rtmp = pre_parse_script (lib_script, &n_included, r+1); // recursively parse
                                        g_free (lib_script);
                                        n_included += 8; // incl. comments below
                                        gchar *stat = g_strdup_printf ("Lines inlucded from <%s> at line %d: %d, Include Level: %d\n",
                                                                       name, i, n_included, r+1);
                                
                                        tmp = g_strconcat (parsed_script, "\n\n",
                                                           "### BEGIN GXSM LIBRARY SCRIPT <", name, ">\n\n",
                                                           rtmp ? rtmp : "## PARSING ERROR: LIB-SCRIPT NOT FOUND", "\n",
                                                           "### ", stat,
                                                           "### END GXSM LIBRARY SCRIPT <", name, ">\n\n",
                                                           NULL);
                                        append (stat);
                                        g_message ("%s", stat);

                                        i += n_included;

                                        g_free (stat);
                                        g_free (parsed_script);
                                        g_free (rtmp);
                                        *b='>';
                                        parsed_script = tmp;
                                } else {
                                        gchar *message = g_strdup_printf("Action script/library parser error at line %d:\n"
                                                                         "%s\n"
                                                                         "Include file <%s> not found.",
                                                                         i,
                                                                         lines[0],
                                                                         name
                                                                         );
                                        g_message ("%s", message);
                                        append(message);
                                        main_get_gapp()->warning (message);
                                        g_free(message);
                                }
                        } else {
                                g_warning ("Pasing Error here: %s", lines[0]);
                                gchar *message = g_strdup_printf("Action script/library parser syntax error at line %d:\n"
                                                                 "%s\n"
                                                                 "Gxsm Library script include example statement:\n"
                                                                 "#GXSM_USE_LIBRARY <gxsm4-lib-utils>\n",
                                                                 i,
                                                                 lines[0]);
                                g_message ("%s", message);
                                append(message);
                                main_get_gapp()->warning (message);
                                g_free(message);
                        }
                } else {
                        tmp = g_strconcat (parsed_script, "\n", lines[0], NULL);
                        g_free (parsed_script);
                        parsed_script = tmp;
                }
                        
                if (lines[1])
                        to_parse = g_strdup (lines[1]);
        } while (lines[0] && lines[1]);

        g_strfreev (lines);
        if (to_parse)
                g_free (to_parse);

        //g_print ("PARSED-SCRIPT\n");
        //g_print (parsed_script);

        if (n_lines)
                *n_lines = i;
        
        return parsed_script;
}

void py_gxsm_console::run_file(GtkButton *btn, gpointer user_data)
{
	py_gxsm_console *pygc = (py_gxsm_console *)user_data;
	GtkTextView *textview;
	GtkTextBuffer *console_file_buf;
	GtkTextIter start_iter, end_iter;
	const gchar *output;
        gchar *script, *parsed_script;

	textview = GTK_TEXT_VIEW(pygc->console_file_content);
	console_file_buf = gtk_text_view_get_buffer(textview);

        if (pygc->user_script_data.cmd) {  // User script is running (or should be)
                pygc->append (N_("\n*** STOP -- User script is currently running. No recursive execution allowed for this console.\n"));
        } else {
                gtk_text_buffer_get_bounds(console_file_buf, &start_iter, &end_iter);
                script = gtk_text_buffer_get_text(console_file_buf,
                                                  &start_iter, &end_iter, FALSE);
                parsed_script = pygc->pre_parse_script (script);
                g_free (script);
                script = parsed_script;

                pygc->push_message_async (N_("\n>>> Executing parsed script >>>\n"));
                pygc->run_command (script, Py_file_input, true, false, false);
                g_free(script);
        }
}

void py_gxsm_console::fix_eols_to_unix(gchar *text)
{
	gchar *p = strchr(text, '\r');
	guint i, j;

	/* Unix */
	if (!p)
		return;

	/* Mac */
	if (p[1] != '\n') {
		do {
			*p = '\n';
		} while ((p = strchr(p+1, '\r')));

		return;
	}

	/* MS-DOS */
	for (i = 0, j = 0; text[i]; i++) {
		if (text[i] != '\r') {
			text[j] = text[i];
			j++;
		}
	}
	text[j] = '\0';
}

void py_gxsm_console::set_check_load_scriptfile (){
        gchar *file_content;
        GError *err = NULL;
        
        if (!g_file_get_contents (script_filename,
                                  &file_content,
                                  NULL,
                                  &err)) {
                gchar *message = g_strdup_printf("Cannot read content of file "
                                                 "'%s': %s",
                                                 script_filename,
                                                 err->message);
                g_clear_error(&err);
                append(message);
                fail = true;
                g_free(message);
                set_script_filename (NULL);
        }
        else {
                GtkTextBuffer *console_file_buf;
                GtkTextView *textview;
                fix_eols_to_unix(file_content);

                // read string which contain last command output
                textview = GTK_TEXT_VIEW (console_file_content);
                console_file_buf = gtk_text_view_get_buffer (textview);
                // append input line
                gtk_text_buffer_set_text(console_file_buf, file_content, -1);
                g_free (file_content);
                fail = false;
        }
}

void py_gxsm_console::open_file_callback_exec (GtkDialog *dialog,  int response, gpointer user_data)
{
	py_gxsm_console *pygc = (py_gxsm_console *)user_data;
        if (!pygc-> query_filename || response == GTK_RESPONSE_ACCEPT){

                if (pygc->query_filename) {
                        GtkFileChooser *chooser = GTK_FILE_CHOOSER (dialog);
                        g_autoptr(GFile) file = gtk_file_chooser_get_file (chooser);
                        gchar *tmp_file_name = g_file_get_parse_name (file);
                        pygc->set_script_filename (tmp_file_name);
                        g_free (tmp_file_name);
                        gtk_window_destroy (GTK_WINDOW (dialog));
                }
                else {
                        /* this is a bit of a kludge, so i want to ensure that using the set
                           filename is chosen explicitly each time*/
                        pygc->query_filename = true;
                }
                pygc->set_check_load_scriptfile ();
                if (pygc->script_memo_active)
                gtk_widget_set_name (pygc->script_memo_active, "normal");
        }
}

void py_gxsm_console::open_file_callback (GSimpleAction *action, GVariant *parameter, gpointer user_data)
{
	py_gxsm_console *pygc = (py_gxsm_console *)user_data;

        if (pygc->query_filename) {
                GtkWidget *chooser = gtk_file_chooser_dialog_new(_("Open Python script"),
                                                                 pygc->window,
                                                                 GTK_FILE_CHOOSER_ACTION_OPEN,
                                                                 _("_Cancel"), GTK_RESPONSE_CANCEL,
                                                                 _("_Open"), GTK_RESPONSE_ACCEPT,
                                                                 NULL);
                if (pygc->script_filename){
                        GFile *gf=g_file_new_for_path (pygc->script_filename);
                        gtk_file_chooser_set_current_folder (GTK_FILE_CHOOSER (chooser), gf, NULL);
                }
        
                GtkFileFilter *filter = gtk_file_filter_new();
                gtk_file_filter_add_mime_type(filter, "text/x-python");
                gtk_file_filter_set_name (filter, "Python");
                gtk_file_filter_add_pattern(filter, "*.py");
                gtk_file_chooser_set_filter (GTK_FILE_CHOOSER(chooser), filter);

                gtk_widget_show (chooser);
                g_signal_connect (chooser, "response",
                                  G_CALLBACK (py_gxsm_console::open_file_callback_exec), pygc);
        } else {
                open_file_callback_exec (NULL, GTK_RESPONSE_ACCEPT, pygc);
        }
}

void py_gxsm_console::open_action_script_callback (GSimpleAction *action, GVariant *parameter, gpointer user_data)
{
	py_gxsm_console *pygc = (py_gxsm_console *)user_data;
	GtkTextBuffer *console_file_buf;
	GtkTextView *textview;
        GVariant *old_state=NULL, *new_state=NULL;
        gchar *file_content;
        GError *err = NULL;

        old_state = g_action_get_state (G_ACTION (action));
        new_state = g_variant_new_string (g_variant_get_string (parameter, NULL));
                
        PI_DEBUG_GM (DBG_L1, "py_gxsm_console open_file action %s activated, state changes from %s to %s\n",
                      g_action_get_name (G_ACTION (action)),
                      g_variant_get_string (old_state, NULL),
                      g_variant_get_string (new_state, NULL));

        pygc->set_script_filename (g_variant_get_string (new_state, NULL));
        if (!g_file_get_contents(pygc->script_filename,
                                 &file_content,
                                 NULL,
                                 &err)) {
                gchar *message = g_strdup_printf("Cannot read content of file "
                                                 "'%s': %s",
                                                 pygc->script_filename,
                                                 err->message);
                g_clear_error(&err);
                pygc->append(message);
                pygc->fail = true;
                g_free(message);
                pygc->set_script_filename (NULL);
        }
        else {
                pygc->fix_eols_to_unix(file_content);

                // read string which contain last command output
                textview = GTK_TEXT_VIEW(pygc->console_file_content);
                console_file_buf = gtk_text_view_get_buffer(textview);
                // append input line
                gtk_text_buffer_set_text(console_file_buf, file_content, -1);
                g_free(file_content);
                pygc->fail = false;
        }
        g_simple_action_set_state (action, new_state);
        g_variant_unref (old_state);
}

void py_gxsm_console::save_file_callback (GSimpleAction *action, GVariant *parameter, gpointer user_data)
{
	py_gxsm_console *pygc = (py_gxsm_console *)user_data;
	GtkTextView *textview;
	GtkTextBuffer *buf;
	GtkTextIter start_iter, end_iter;
	gchar *script;
	FILE *f;

	if (pygc->script_filename == NULL) {
		pygc->save_file_as_callback (NULL, NULL, user_data);
	}
	else {
		textview = GTK_TEXT_VIEW (pygc->console_file_content);
		buf = gtk_text_view_get_buffer(textview);
		gtk_text_buffer_get_bounds(buf, &start_iter, &end_iter);
		script = gtk_text_buffer_get_text(buf, &start_iter, &end_iter, FALSE);
		f = g_fopen (pygc->script_filename, "wb");
		if (f) {
			fwrite(script, 1, strlen(script), f);
			fclose(f);
                        pygc->set_script_filename ();
		}
		else {
			gchar *message = g_strdup_printf("Cannot open file '%s': %s",
							 pygc->script_filename,
							 g_strerror(errno));
			pygc->append(message);
			g_free(message);
                        pygc->set_script_filename ("invalid file");
		}
		g_free(script);
	}
}

void py_gxsm_console::save_file_as_callback_exec (GtkDialog *dialog,  int response, gpointer user_data)
{
	py_gxsm_console *pygc = (py_gxsm_console *)user_data;
        if (response == GTK_RESPONSE_ACCEPT){
                GtkFileChooser *chooser = GTK_FILE_CHOOSER (dialog);
                g_autoptr(GFile) file = gtk_file_chooser_get_file (chooser);
                gchar *tmp_file_name = g_file_get_parse_name (file);
                pygc->set_script_filename (tmp_file_name);
                g_free (tmp_file_name);
		pygc->save_file_callback (NULL, NULL, user_data);
	}
        gtk_window_destroy (GTK_WINDOW (dialog));
}

void py_gxsm_console::save_file_as_callback (GSimpleAction *action, GVariant *parameter, gpointer user_data)
{
	py_gxsm_console *pygc = (py_gxsm_console *)user_data;
	GtkWidget *chooser = gtk_file_chooser_dialog_new (_("Save Script as"),
                                                          NULL,
                                                          GTK_FILE_CHOOSER_ACTION_SAVE,
                                                          _("_Cancel"), GTK_RESPONSE_CANCEL,
                                                          _("_Save"), GTK_RESPONSE_ACCEPT,
                                                          NULL);

	GtkFileFilter *filter = gtk_file_filter_new();
        gtk_file_filter_add_mime_type(filter, "text/x-python");
        gtk_file_filter_set_name (filter, "Python");
        gtk_file_filter_add_pattern(filter, "*.py");
        gtk_file_chooser_set_filter (GTK_FILE_CHOOSER(chooser), filter);

        // FIX-ME GTK4
	//gtk_file_chooser_set_do_overwrite_confirmation(GTK_FILE_CHOOSER (chooser), TRUE);
	//gtk_file_chooser_set_current_folder(GTK_FILE_CHOOSER (chooser), default_folder_for_saving);
	gtk_file_chooser_set_current_name (GTK_FILE_CHOOSER (chooser), "Untitled document");

        gtk_widget_show (chooser);
        g_signal_connect (chooser, "response", G_CALLBACK (py_gxsm_console::save_file_as_callback_exec), pygc);
}

void py_gxsm_console::configure_callback (GSimpleAction *action, GVariant *parameter, 
                                          gpointer user_data){
        //py_gxsm_console *pygc = (py_gxsm_console *) user_data;
        GVariant *old_state, *new_state;

        old_state = g_action_get_state (G_ACTION (action));
        new_state = g_variant_new_boolean (!g_variant_get_boolean (old_state));
                
        g_print ("Toggle action %s activated, state changes from %d to %d\n",
                 g_action_get_name (G_ACTION (action)),
                 g_variant_get_boolean (old_state),
                 g_variant_get_boolean (new_state));

        g_simple_action_set_state (action, new_state);
        g_variant_unref (old_state);
        
	if (g_variant_get_boolean (new_state)){
		;
	}
}


void py_gxsm_console::restart_interpreter_callback(GSimpleAction *action, GVariant *parameter,
                                          gpointer user_data){
        py_gxsm_console *pygc = (py_gxsm_console *) user_data;

        const gchar *cmd = "";
        int mode = Py_file_input;
        pygc->push_message_async (N_("\n\nRestarting Gxsm Python.\n\n"));
        pygc->run_command (cmd, mode, false, true, true);
}


static GActionEntry win_py_gxsm_action_entries[] = {
	{ "pyfile-open", py_gxsm_console::open_file_callback, NULL, NULL, NULL },
	{ "pyfile-save", py_gxsm_console::save_file_callback, NULL, NULL, NULL },
	{ "pyfile-save-as", py_gxsm_console::save_file_as_callback, NULL, NULL, NULL },

	{ "pyfile-action-use", py_gxsm_console::open_action_script_callback, "s", "'sf1'", NULL },

	{ "pyremote-configure", py_gxsm_console::configure_callback, NULL, NULL, NULL },
        { "pyremote-restart-interpreter", py_gxsm_console::restart_interpreter_callback, NULL, NULL, NULL },
};

void py_gxsm_console::AppWindowInit(const gchar *title, const gchar *sub_title){

        PI_DEBUG_GM (DBG_L2, "pyremote Plugin :: AppWindoInit() -- building Console AppWindow.");

        //SET_PCS_GROUP("plugin_libpyremote");
        gsettings = g_settings_new (GXSM_RES_BASE_PATH_DOT".pcs.plugin-libpyremote");

        app_window = gxsm4_app_window_new (GXSM4_APP (main_get_gapp()->get_application ()));
        window = GTK_WINDOW (app_window);

        header_bar = gtk_header_bar_new ();
        gtk_widget_show (header_bar);

        g_action_map_add_action_entries (G_ACTION_MAP (app_window),
                                         win_py_gxsm_action_entries, G_N_ELEMENTS (win_py_gxsm_action_entries),
                                         this);

        // create window PopUp menu  ---------------------------------------------------------------------
        file_menu = gtk_popover_menu_new_from_model (G_MENU_MODEL (main_get_gapp()->get_plugin_pyremote_file_menu ()));
        //g_assert (GTK_IS_MENU (file_menu));

        // attach popup file menu button --------------------------------
        GtkWidget *header_menu_button = gtk_menu_button_new ();
        gtk_menu_button_set_icon_name (GTK_MENU_BUTTON (header_menu_button), "document-open-symbolic");
        gtk_menu_button_set_popover (GTK_MENU_BUTTON (header_menu_button), file_menu);
        gtk_header_bar_pack_end (GTK_HEADER_BAR (header_bar), header_menu_button);
        gtk_widget_show (header_menu_button);

        // attach execute action buttons --------------------------------
        GtkWidget *header_action_button = gtk_button_new ();
        gtk_button_set_icon_name (GTK_BUTTON (header_action_button), "system-run-symbolic");
        gtk_header_bar_pack_end (GTK_HEADER_BAR (header_bar), header_action_button);
        gtk_widget_show (header_action_button);
	g_signal_connect (header_action_button, "clicked", G_CALLBACK(py_gxsm_console::run_file), this);
	gtk_widget_set_tooltip_text (header_action_button, N_("Execute Script"));

        header_action_button = gtk_button_new ();
        gtk_button_set_icon_name (GTK_BUTTON (header_action_button), "edit-clear-all-symbolic");
        gtk_header_bar_pack_end (GTK_HEADER_BAR (header_bar), header_action_button);
        gtk_widget_show (header_action_button);
        g_signal_connect (header_action_button, "clicked", G_CALLBACK(py_gxsm_console::clear_output), this);
	gtk_widget_set_tooltip_text (header_action_button, N_("Clear Console Output"));

        header_action_button = gtk_button_new ();
        gtk_button_set_icon_name (GTK_BUTTON (header_action_button), "system-shutdown-symbolic");
        gtk_header_bar_pack_end (GTK_HEADER_BAR (header_bar), header_action_button);
        gtk_widget_show (header_action_button);
	g_signal_connect (header_action_button, "clicked", G_CALLBACK(py_gxsm_console::kill), this);
	gtk_widget_set_tooltip_text (header_action_button, N_("Abort Script"));

        SetTitle (title, "no script file name.");
        gtk_window_set_titlebar (GTK_WINDOW (window), header_bar);

	v_grid = gtk_grid_new ();
        gtk_window_set_child (GTK_WINDOW (window), v_grid);
	g_object_set_data (G_OBJECT (window), "v_grid", v_grid);

	gtk_widget_show (GTK_WIDGET (window));

        PI_DEBUG_GM (DBG_L3, "pyremote Plugin :: AppWindoInit() -- building Console AppWindow -- calling GUI builder.");
        create_gui ();
        gui_ready = true;
        PI_DEBUG_GM(DBG_L3, "pyremote Plugin :: AppWindoInit() -- Console AppWindow ready.");

        set_window_geometry ("python-console");

        g_idle_add (preset_panes, this);
        
        PI_DEBUG_GM(DBG_L3, "pyremote Plugin :: AppWindoInit() -- done.");
}


int py_gxsm_console::callback_toolbar_script (GtkWidget *widget, py_gxsm_console *self){
        PI_DEBUG_GP (DBG_L3, "%s \n",__FUNCTION__);
        const gchar *fn = gtk_button_get_label (GTK_BUTTON (widget));
        g_message ("py_gxsm_console::callback_toolbar_script: >%s< -> %s", (const gchar*)g_object_get_data(G_OBJECT(widget), "key"), fn);

        self->set_script_filename (fn);
        self->py_gxsm_console::set_check_load_scriptfile ();

        if (self->script_memo_active)
                gtk_widget_set_name (self->script_memo_active, "normal");

        const gchar *color = g_strdup_printf("cyan");
        gtk_widget_set_name (widget, color);
        g_free (color);
        self->script_memo_active = widget;

        return 0;
}

void py_gxsm_console::callback_set_toolbar_script(GtkGestureClick *gesture, int n_press, double x, double y, py_gxsm_console *self) {
        // Your right-click action goes here
        g_message ("py_gxsm_console::callback_set_toolbar_script: >%s< to %s", (const gchar*)g_object_get_data(G_OBJECT(gesture), "key"), self->script_filename);

        gtk_button_set_label (GTK_BUTTON (g_object_get_data(G_OBJECT(gesture), "button")), self->script_filename);

        if (self->script_memo_active)
                gtk_widget_set_name (self->script_memo_active, "normal");

        const gchar *color = g_strdup_printf("cyan");
        gtk_widget_set_name (GTK_WIDGET (g_object_get_data(G_OBJECT(gesture), "button")), color);
        g_free (color);
        self->script_memo_active = g_object_get_data(G_OBJECT(gesture), "button");

        gtk_label_set_ellipsize (GTK_LABEL (gtk_button_get_child (GTK_BUTTON (g_object_get_data(G_OBJECT(gesture), "button")))), PANGO_ELLIPSIZE_START);
}

void py_gxsm_console::create_gui ()
{
	GtkWidget *console_scrolledwin, *file_scrolledwin, *frame, *sc_grid;
	GtkWidget *entry_input;

	GtkTextView *file_textview, *output_textview;
	//PangoFontDescription *font_desc;
        
	BuildParam *bp;
	BuildParam *bp_sc;
	UnitObj *null_unit;

	GtkSourceLanguageManager *manager;
	GtkSourceBuffer *sourcebuffer;
	GtkSourceLanguage *language;

        PI_DEBUG_GM(DBG_L2, "pyremote Plugin :: create_gui() -- building GUI elements.");
        
        sc_grid = gtk_grid_new ();

        bp = new BuildParam (v_grid, NULL, main_get_gapp()->RemoteEntryList);



	// TOOLBAR SCRIPT LOAD MEMO BUTTONs
	const gchar *keys[] = { "TMSA", "TMSB", "TMSC", "TMSD", "TMSE", "TMSF", NULL };

        GtkWidget *tbar = gtk_grid_new ();
        bp->grid_add_widget (tbar, 82);
        BuildParam *tbp = new BuildParam (tbar, NULL, main_get_gapp()->RemoteEntryList);
	for (int i=0; keys[i]; ++i) {
		gchar *tbmemoid  = g_strdup_printf ("tbmemo-sf%c", 'a'+i);             
		gchar *gckey  = g_strdup_printf ("GVP_set_%s", keys[i]);
                tbp->grid_add_button (N_(keys[i]), "Click to load, RMB: associate script", 1,
                                     G_CALLBACK (callback_toolbar_script), this,
                                     "key", gckey);
                GtkGesture *gesture = gtk_gesture_click_new();
                g_object_set_data(G_OBJECT(gesture), "key", gckey);
                g_object_set_data(G_OBJECT(gesture), "button", tbp->button);

                gtk_gesture_single_set_button (GTK_GESTURE_SINGLE(gesture), 3);
                gtk_widget_add_controller (GTK_WIDGET(tbp->button), GTK_EVENT_CONTROLLER(gesture));
                g_signal_connect (gesture, "pressed", G_CALLBACK(callback_set_toolbar_script), this);

                // gtk_button_set_can_shrink (GTK_BUTTON (tbp->button), TRUE); // new GTK4 function. But not really require with the below ellipsize setting.

                g_settings_bind (gsettings, tbmemoid,
                                 G_OBJECT (gtk_button_get_child (GTK_BUTTON (tbp->button))), "label",
                                 G_SETTINGS_BIND_DEFAULT);

                gtk_label_set_ellipsize (GTK_LABEL (gtk_button_get_child (GTK_BUTTON (tbp->button))), PANGO_ELLIPSIZE_START);

                g_free (tbmemoid);
        }

        bp->new_line();
	// create static structure;
	exec_value = 50.0; // mid value

	// window
        hpaned_scpane = gtk_paned_new (GTK_ORIENTATION_HORIZONTAL);
        gtk_widget_set_vexpand (hpaned_scpane, TRUE);
        gtk_widget_set_hexpand (hpaned_scpane, TRUE);
        bp->grid_add_widget (hpaned_scpane, 100);
	gtk_widget_show (hpaned_scpane);
        
	vpaned = gtk_paned_new (GTK_ORIENTATION_VERTICAL);
        gtk_widget_set_hexpand (vpaned, TRUE);
        gtk_widget_set_vexpand (vpaned, TRUE);
	gtk_widget_show (vpaned);

	gtk_paned_set_start_child (GTK_PANED(hpaned_scpane), vpaned);
        
        bp->new_line ();

	file_scrolledwin = gtk_scrolled_window_new();
	gtk_paned_set_start_child (GTK_PANED(vpaned), file_scrolledwin);
	gtk_widget_show (file_scrolledwin);
        
	gtk_scrolled_window_set_policy(GTK_SCROLLED_WINDOW(file_scrolledwin),
				       GTK_POLICY_AUTOMATIC,
				       GTK_POLICY_AUTOMATIC);

	console_scrolledwin = gtk_scrolled_window_new();
	gtk_scrolled_window_set_policy(GTK_SCROLLED_WINDOW(console_scrolledwin),
				       GTK_POLICY_AUTOMATIC,
				       GTK_POLICY_AUTOMATIC);

	gtk_paned_set_end_child (GTK_PANED(vpaned), console_scrolledwin);
	gtk_widget_show (console_scrolledwin);

	// console output
	console_output = gtk_text_view_new();
	output_textview = GTK_TEXT_VIEW (console_output);
        /* create an auto-updating 'always at end' marker to scroll */
        GtkTextBuffer *text_buffer = gtk_text_view_get_buffer (GTK_TEXT_VIEW (console_output));
        GtkTextIter text_iter_end;
        gtk_text_buffer_get_end_iter (text_buffer, &text_iter_end);

        console_mark_end = gtk_text_buffer_create_mark (text_buffer,
                                                        NULL,
                                                        &text_iter_end,
                                                        FALSE);

        gtk_scrolled_window_set_child (GTK_SCROLLED_WINDOW (console_scrolledwin), console_output);
        gtk_widget_show (console_output);
	gtk_text_view_set_editable(output_textview, FALSE);

	// source view file buffer
        sourcebuffer = gtk_source_buffer_new (NULL);
        console_file_content = gtk_source_view_new_with_buffer (sourcebuffer);
	file_textview = GTK_TEXT_VIEW(console_file_content);
	gtk_source_view_set_show_line_numbers(GTK_SOURCE_VIEW(file_textview), TRUE);
	gtk_source_view_set_auto_indent(GTK_SOURCE_VIEW(file_textview), TRUE);
	manager = gtk_source_language_manager_get_default();

	language = gtk_source_language_manager_get_language(manager, "pygwy");
	if (!language)
		language = gtk_source_language_manager_get_language(manager, "python");
	gtk_source_buffer_set_language(sourcebuffer, language);
	gtk_source_buffer_set_highlight_syntax(sourcebuffer, TRUE);

        gtk_widget_set_name (GTK_WIDGET(console_file_content), "remote-source-view");
        
	// set font
	//font_desc = pango_font_description_from_string ("Monospace 8");
	//gtk_widget_override_font (console_file_content, font_desc);
        //gtk_widget_override_font (console_output, font_desc);
	//pango_font_description_free (font_desc);

	gtk_scrolled_window_set_child (GTK_SCROLLED_WINDOW (file_scrolledwin), console_file_content);
        gtk_widget_show (console_file_content);
	gtk_text_view_set_editable (file_textview, TRUE);

	frame = gtk_frame_new (N_("Command"));
	entry_input = gtk_entry_new ();
	gtk_frame_set_child (GTK_FRAME (frame), entry_input);
        gtk_widget_show (frame);
        gtk_widget_show (entry_input);
	gtk_entry_set_invisible_char (GTK_ENTRY(entry_input), 9679);
	gtk_widget_grab_focus (GTK_WIDGET(entry_input));
        bp->grid_add_widget (frame, 80);
        
	null_unit = new UnitObj(" "," ");
	bp->grid_add_ec ("Script Control", null_unit, &exec_value, 0.0, 100.0, "4g", 1., 10., "script-control");

        main_get_gapp()->RemoteEntryList = bp->get_remote_list_head ();

	GtkWidget *scsc = gtk_scrolled_window_new();
	gtk_scrolled_window_set_policy(GTK_SCROLLED_WINDOW(scsc),
				       GTK_POLICY_AUTOMATIC,
				       GTK_POLICY_AUTOMATIC);

	gtk_paned_set_end_child (GTK_PANED(hpaned_scpane), scsc);
	gtk_widget_show (scsc);
	gtk_scrolled_window_set_child (GTK_SCROLLED_WINDOW (scsc), sc_grid);

        
        bp_sc = new BuildParam (sc_grid, NULL, gapp->RemoteEntryList);
        for(int i=0; i<NUM_SCV; ++i){
                sc_value[i] = 0.0;
                gchar *l = g_strdup_printf ("SC%d",i+1);
                gchar *id = g_strdup_printf ("py-sc%02d",i+1);
                scec = bp_sc->grid_add_ec (l, null_unit, &sc_value[i], -1e10, 1e10, "g", 1., 10., id);
                sc_label[i] = bp_sc->label;
                g_free (l);
                g_free (id);
                bp_sc->new_line ();
        }
        gapp->RemoteEntryList = bp_sc->get_remote_list_head ();
        
	g_signal_connect(entry_input, "activate",
			 G_CALLBACK(py_gxsm_console::command_execute), this);
        
	gtk_text_view_set_wrap_mode (output_textview, GTK_WRAP_WORD_CHAR);

        gtk_widget_show (v_grid);

        PI_DEBUG_GM(DBG_L2, "pyremote Plugin :: console_create_gui() -- building GUI elements.... completed.");
}

gboolean py_gxsm_console::preset_panes (gpointer user_data)
{
        py_gxsm_console *pygc = (py_gxsm_console*) user_data;

        int scwidth=0;
        scwidth = gtk_widget_get_width (pygc->scec);
        scwidth += gtk_widget_get_width (pygc->sc_label[0]);

        if (scwidth > 0){
        
                int hwidth = gtk_widget_get_width (pygc->hpaned_scpane);
                gtk_paned_set_position (GTK_PANED(pygc->hpaned_scpane), hwidth-scwidth);
                
                int vheight = gtk_widget_get_height (pygc->vpaned);
                gtk_paned_set_position (GTK_PANED(pygc->vpaned), (int)(vheight*0.67));

                PI_DEBUG_GP (DBG_L1, "PYRemote: hw: %d, scw: %d, vh: %d", hwidth, scwidth, vheight);
        }
        return G_SOURCE_REMOVE; // finish IDLE task
}

// Small idiotic function to create a file with some pyremote example commands if none is found.
void  py_gxsm_console::write_example_file(void)
{
	std::ofstream example_file;
	example_file.open(example_filename);
	example_file << "\n#Since no default file / script was found, here are some\n"
		"# things you can do with the python interface.\n\n"
                "# Please visit/install gxsm4-lib-utils.py, ... before executing this:\n"
                "# Simply visit Menu/Libraries/Lib Utils first.\n"
                "\n"
                "#GXSM_USE_LIBRARY <gxsm4-lib-scan>\n"
                "\n"
		"# You can also create the more extensive default/example tools collection: File->Use default.\n"
		"# - see the manual for more information\n"
                "# Load scan support object from library\n"
                "\n"
                "scan = scan_control()\n"
                "\n"
		"# Execute to try these\n"
		"c = gxsm.get(\"script-control\")\n"
		"print \"Control value: \", c\n"
		"if c < 50:\n"
		"    print \"control value below limit - aborting!\"\n"
		"    print \"you can set the value in the window above\"\n"
		"    # you could set Script_Control like any other variable - see below\n"
		"else:\n"
		"    gxsm.set (\"RangeX\",\"200\")\n"
		"    gxsm.set (\"RangeY\",\"200\")\n"
		"    gxsm.set (\"PointsX\",\"100\")\n"
		"    gxsm.set (\"PointsY\",\"100\")\n"
		"    gxsm.set (\"dsp-fbs-bias\",\"0.1\")\n"
		"    gxsm.set (\"dsp-fbs-mx0-current-set\",\"1.5\")\n"
		"    gxsm.set (\"dsp-fbs-cp\", \"25\")\n"
		"    gxsm.set (\"dsp-fbs-ci\", \"20\")\n"
		"    gxsm.set (\"OffsetX\", \"0\")\n"
		"    gxsm.set (\"OffsetY\", \"0\")\n"
		"#    gxsm.action (\"DSP_CMD_AUTOAPP\")\n"
		"    gxsm.sleep (10)\n"
                "\n"
		"    #gxsm.startscan ()\n"
                "\n"
                "    scan.run_set ([-0.6, -0.4, -0.3])  # simply executes a scan for every bias voltage given in the list.\n"
                "\n"
	        "    gxsm.moveto_scan_xy (100.,50.)\n";
	example_file.close();
}

void py_gxsm_console::run(gchar *info)
{
	PyObject *d;

	PI_DEBUG_GM(DBG_L2, "pyremote Plugin :: console_run()");

        // are we up already? just make sure to (re) present window, else create
        if (gui_ready){
                gtk_window_present (GTK_WINDOW(window));
		return;
	} else {
		AppWindowInit (pyremote_pi.help);
        }

        append("Welcome to the PyRemote Control for GXSM: Python Version is ");
        append(Py_GetVersion());
        if (info)
                append(info);
              
	script_filename = NULL;
        fail = false;

	// try loading the default pyremote file
	// script_filename = g_strdup_printf("%s.py", xsmres.PyremoteFile);
	script_filename = g_settings_get_string (gsettings, "last-script-filename");
        SetTitle (pyremote_pi.help, script_filename);
        
	query_filename = false;

	PI_DEBUG_GM(DBG_L1, "Pyremote console opening >%s< ", script_filename);
	open_file_callback (NULL, NULL, this);

	// put some small sommand example if no file is found
	if (fail) {
                PI_DEBUG(DBG_L1, "Pyremote console opening failed. Generating example.");
		query_filename = false;
		write_example_file();
		script_filename = g_strdup(example_filename);
		open_file_callback (NULL, NULL, this);
	}

        append("\n\n");

        PI_DEBUG_GM(DBG_L2, "pyremote Plugin :: console_run() -- startup finished and ready. Standing by.");
}

void py_gxsm_console::command_execute(GtkEntry *entry, gpointer user_data)
{
	py_gxsm_console *pygc = (py_gxsm_console *)user_data;
	gchar *input_line;
	const gchar *command;
	GString *output;

        input_line = g_strconcat(">>> ", gtk_entry_buffer_get_text (GTK_ENTRY_BUFFER (gtk_entry_get_buffer (GTK_ENTRY (entry)))), "\n", NULL);
	output = g_string_new(input_line);
	command = gtk_entry_buffer_get_text (GTK_ENTRY_BUFFER (gtk_entry_get_buffer (GTK_ENTRY (entry))));
	output = g_string_append(output,
				 pygc->run_command(command, Py_single_input,
                                                   false, false, false));

	pygc->append((gchar *)output->str);
	g_string_free(output, TRUE);

	gtk_editable_select_region(GTK_EDITABLE(entry), 0, -1);
}

// -------------------------------------------------- GXSM PLUGIN INTERFACE

static void run_action_script_callback (gpointer data){
        const gchar *name = *(gchar**)data;
        py_gxsm_remote_console->run_action_script (name);
}

// -- SHM support funcions ---

int pickle_pyobject_to_buffer(PyObject* obj, char *buffer, size_t max_buffer_len) {
        int res = -1;
        Py_buffer view;
        PyObject *pickle_module = NULL, *pickled_bytes = NULL;

        pickle_module = PyImport_ImportModule("pickle");
        if (!pickle_module) {
                PyErr_Print();
                return res;
        }

        pickled_bytes = PyObject_CallMethod(pickle_module, "dumps", "(O)", obj, NULL);
        if (!pickled_bytes) {
                g_message ("Pickle dumps error:");
                PyErr_Print();
                Py_DECREF(pickle_module);
                return res;
        }

        Py_DECREF(pickle_module);

        if (PyObject_GetBuffer(pickled_bytes, &view, PyBUF_SIMPLE) == 0) {
                /* Success: now you can use the buffer view.buf and view.len */
                PI_DEBUG_GM(DBG_L2, "Buffer length: %zd bytes", view.len);
                PI_DEBUG_GM(DBG_L2, "Buffer content (first few bytes): %.*s", (int)(view.len > 10 ? 10 : view.len), (char*)view.buf);

                if (view.len+128+8 < max_buffer_len){
                        *(guint64*)(buffer) = (guint64)view.len;
                        memcpy ((char*)(buffer + 8), (char*)view.buf, view.len);
                        res=0;
                } else {
                        g_warning("Error: too big");
                        res = -3;
                }
                PyBuffer_Release(&view); // GetBuffer holds a ref on pickled_bytes until released
        } else {                        
                /* Error occurred (e.g., the element doesn't support the buffer protocol) */
                PyErr_Print();
                g_warning("Error: Could not get buffer from tuple element");
                res = -2;
        }
        Py_DECREF(pickled_bytes);

        return res;
}

PyObject* unpickle_from_buffer(const char* buffer) {
        Py_ssize_t data_size = *(guint*)(buffer);
        const char* pickled_data = buffer+8;
        PyObject *pName, *pFunc, *pBytes, *pObject = NULL;
        PyObject *pickle_module = NULL;
        
        pickle_module = PyImport_ImportModule("pickle");
        if (!pickle_module) {
                PyErr_Print();
                return NULL;
        }

        // 2. Get the 'loads' function from the 'pickle' module
        pFunc = PyObject_GetAttrString(pickle_module, "loads");
        if (pFunc == NULL || !PyCallable_Check(pFunc)) {
                Py_XDECREF(pFunc);
                Py_DECREF(pickle_module);
                return NULL;
        }

        // 3. Create a Python bytes object from the C memory buffer
        // This creates a *copy* of the data. For zero-copy, a more advanced approach using
        // the buffer protocol might be needed, but this is simpler.
        pBytes = PyBytes_FromStringAndSize(pickled_data, data_size);
        if (pBytes == NULL) {
                Py_DECREF(pFunc);
                Py_DECREF(pickle_module);
                return NULL;
        }

        // 4. Call the 'loads' function with the bytes object as an argument
        pObject = PyObject_CallFunctionObjArgs(pFunc, pBytes, NULL);

        // 5. Clean up intermediate references
        Py_DECREF(pBytes);
        Py_DECREF(pFunc);
        Py_DECREF(pickle_module);

        // 6. Return the result (the caller owns this new reference)
        // pObject is NULL if an exception occurred during the loads call
        if (pObject == NULL) {
                // An exception will be set in the Python interpreter state; the C code
                // should check and handle this (e.g., print the error using PyErr_Print()).
                PyErr_Print();
                return NULL;
        }

        return pObject;
}

// SHM Server for external python process interfacing to Gxsm
gpointer PySHMServer_Run(gpointer data){
        sigset_t wait_set;

        // tmp SHM data exchange block created and reused/resized as needed
        const char *gxsm_shm_data = "/gxsm4_py_shm_data_block";
        static int shm_data_fd = -1;
        static void *shm_data_ptr = NULL;
        static size_t shm_data_size = 16*1048576+128; // make it a PyObject! -- fixed 16MB block + header for methode name and actual data size, fixed for a start.

        PI_DEBUG_GM (DBG_L1, "PySHM: Init PySHM Server startup.");

        // separate for huge return data blocks????
        if (shm_data_fd == -1){
                PI_DEBUG_GM (DBG_L1, "PySHM: Init and open of %s.", gxsm_shm_data);
                shm_data_fd = shm_open(gxsm_shm_data, O_CREAT | O_RDWR, 0666);
                if (shm_data_fd == -1) {
                        g_error ("PySHM: Error shm_open of %s.", gxsm_shm_data);
                        return NULL;
                }
        
                // Resize the shared memory object to the desired size
                if (ftruncate (shm_data_fd, shm_data_size) == -1) {
                        g_error ("PySHM: Error ftruncate of %s.", gxsm_shm_data);
                        return NULL;
                }
        
                // Map the shared memory object into the process address space
                shm_data_ptr = mmap(NULL, shm_data_size, PROT_READ | PROT_WRITE, MAP_SHARED, shm_data_fd, 0);
                if (shm_data_ptr == MAP_FAILED) {
                        g_error("PySHM: Error mmap");
                        return NULL;
                }
        }

        // exit and cleanup only
        if (data == NULL){
                if (GPOINTER_TO_INT(data) == 99){
                        if (shm_data_fd > 0){
                                if (munmap(shm_data_ptr, shm_data_size) == -1) {
                                        g_error("PySHM: Error data block munmap");
                                        return;
                                }
                                // Close the shared memory file descriptor
                                if (close(shm_data_fd) == -1) {
                                        g_error("Error close data block shm fd");
                                        return 1;
                                }
                
                                // Unlink the shared memory object
                                if (shm_unlink(gxsm_shm_data) == -1) {
                                        g_error("Error shm_unlink data block shm");
                                        return 1;
                                }
                                shm_data_ptr = NULL;
                                shm_data_fd = -1;
                                shm_data_size = 0;
                        }

                        PI_DEBUG_GM(DBG_L1, "PySHM: Cleanup and exit PySHM Server only.");
                } else {
                        PI_DEBUG_GM(DBG_L1, "PySHM: Init PySHM Server only.");
                }
                return NULL;
        }

        PI_DEBUG_GM(DBG_L2, "PySHM Server: Setting up Signal Wait for SIGUSR1.\n");
        sigemptyset (&wait_set);
        sigaddset   (&wait_set, SIGUSR1);
        //sigaddset   (&wait_set, SIGTERM);
        
        PI_DEBUG_GM(DBG_L1, "PySHM: Init PySHM Server ready and waiting for signal.");

        for (int sig;;){
                // sigwait() blocks until a our SIGUSR1 signal in the signal_set is received
                if (sigwait (&wait_set, &sig)) // waiting here for signal
                        g_warning ("PhSHM thread: sigwait error");
                if (sig != SIGUSR1){
                        g_warning ("PhSHM thread: unexpected signal received. Ignoring.");
                        continue;
                }
        
                for (PyMethodDef *ml=GxsmPyMethods; ml->ml_name; ml++){
                        PI_DEBUG_GM(DBG_L1, "PySHM searching method %s in %s", (char*)shm_data_ptr, ml->ml_name);
                        if (!strncmp (ml->ml_name, (char*)shm_data_ptr, 64)){ // first 64 bytes holding the method name
                                PI_DEBUG_GM(DBG_L1, "PySHM: executing Method %s. Doc: %s", ml->ml_name, ml->ml_doc);
                                switch (ml->ml_flags){
                                case METH_VARARGS: {
                                        if (Py_IsInitialized()) {

                                                PyGILState_STATE gstate;
                                                gstate = PyGILState_Ensure();

                                                // convert SHM block to PyObject
                                                PyObject* py_args = unpickle_from_buffer(shm_data_ptr+128); // new ref
                                                if (!py_args){
                                                        *(gint64*)(shm_data_ptr+100) = -5; // RETURN code Error: bad args block
                                                        g_warning ("PySHM: could not unpickle arguments for >gxsm.%s(..)<", ml->ml_name);
                                                        PyGILState_Release(gstate);
                                                        break;
                                                }

                                                PyObject *pstr = PyObject_Str(py_args);
                                                if (pstr != NULL) {
                                                        const char *cstr = PyUnicode_AsUTF8(pstr);
                                                        if (cstr != NULL) {
                                                                PI_DEBUG_GM(DBG_L2, "Object representation: %s", cstr);
                                                        }
                                                        Py_DECREF(pstr);
                                                }

                                                PI_DEBUG_GM(DBG_L2, "Calling PyC function %x", (unsigned int)ml->ml_meth); 
                                                PyObject* ret = (*ml->ml_meth)(NULL, py_args);

                                                PI_DEBUG_GM(DBG_L2, "Result is ");
                                                pstr = PyObject_Str(ret);
                                                if (pstr != NULL) {
                                                        const char *cstr = PyUnicode_AsUTF8(pstr);
                                                        if (cstr != NULL) {
                                                                PI_DEBUG_GM(DBG_L2, "Object representation: %s", cstr);
                                                        }
                                                        Py_DECREF(pstr);
                                                }

                                                //if (assemble_buffer_from_tuple_element (ret, (char*)(shm_data_ptr+128), shm_data_size-128)){

                                                if (pickle_pyobject_to_buffer(ret, (char*)(shm_data_ptr+128), shm_data_size-128)){
                                                        *(gint64*)(shm_data_ptr+100) = -1; // RETURN code Error. Return data block is invalid.
                                                        g_warning ("PySHM: Error return data exceeds max SHM size or bad return data.");
                                                } else {
                                                        PI_DEBUG_GM(DBG_L2, "OK");
                                                        *(gint64*)(shm_data_ptr+100) = 0; // RETURN code ok. Return data is ready.
                                                }
                                                // both are new references owned here -- release them (leaked every PySHM call before)
                                                Py_XDECREF(ret);
                                                Py_DECREF(py_args);
                                                if (PyErr_Occurred()) PyErr_Clear();

                                                PyGILState_Release(gstate);
                                        } else {
                                                *(gint64*)(shm_data_ptr+100) = -2; // RETURN code Error.
                                                g_warning("PySHM: Python is not initiailized.");
                                        }
                                        break;
                                }
                                default:
                                        *(gint64*)(shm_data_ptr+100) = -3; // RETURN code Error.
                                        g_warning("PySHM: Method FLAGS are not supported. Ignoring");
                                        break;
                                }
                                break;
                        } else if (!(ml+1)->ml_name){ // at end?
                                *(gint64*)(shm_data_ptr+100) = -4; // RETURN code Error.
                                g_warning("PySHM: Unknown PyRemote Method or Action Request. Ignoring >gxsm.%s(..)<", (char*)shm_data_ptr);
                        }
                }
        }
        
        return NULL;
}

// init-Function
static void pyremote_init(void)
{
	/* Python will search for remote.py in the directories, defined
	   by PYTHONPATH. */
	PI_DEBUG_GM(DBG_L2, "pyremote Plugin Init");
	if (!getenv("PYTHONPATH")){
		PI_DEBUG_GM(DBG_L2, "pyremote: PYTHONPATH is not set.");
		PI_DEBUG_GM(DBG_L2, "pyremote: Setting to '.'");
		setenv("PYTHONPATH", ".", 0);
	}

	if (!py_gxsm_remote_console){
		py_gxsm_remote_console = new py_gxsm_console (main_get_gapp() -> get_app ());
	
                main_get_gapp()->ConnectPluginToRemoteAction (run_action_script_callback);
        }
        


        if (gxsm_new_instance){
                PI_DEBUG_GM(DBG_L1,
                            "Skipping pyremote PySHM Init -- gxsm4 started a alternate instance (-s).\n"
                            "No external python SHM connetion to this gxsm4 process.\n"
                            "Beware of potential porcess signal ID mixups from extern!");
                return;
        }
        
        // Init PySHM external interface
	PI_DEBUG_GM(DBG_L2, "pyremote PySHM Init");

        static int dummy;
        g_thread_new (NULL, PySHMServer_Run, &dummy);
        
        py_gxsm_remote_console->run("\nPy Remote Console Init...");
        py_gxsm_remote_console->start_console_thread ();
}


// StartUp PyRemote
void pyremote_run( GtkWidget *w, void *data ){
	PI_DEBUG_GM(DBG_L2, "pyremote Plugin Run Console.");

        // check if we are created -- should be.
        if (!py_gxsm_remote_console)
		py_gxsm_remote_console = new py_gxsm_console (main_get_gapp() -> get_app ());

        
	PI_DEBUG_GM(DBG_L2, "pyremote Plugin Run: Console-Run");
	py_gxsm_remote_console->run("\nINIT FOR RUN TASK\n");
}

// cleanup-Function
static void pyremote_cleanup(void)
{
	PI_DEBUG_GM(DBG_L2, "Pyremote Plugin Cleanup");
	if (py_gxsm_remote_console){
                PI_DEBUG(DBG_L3, "Pyremote Plugin: saving geometry forced now.");
                py_gxsm_remote_console->SaveGeometry (); // some what needed and now it running the destruictor also. Weird.
                PI_DEBUG(DBG_L3, "Pyremote Plugin: shutting down python console thread.");
                if (py_gxsm_remote_console->shutdown_python ()){
                        PI_DEBUG(DBG_L3, "Pyremote Plugin: closing up remote control console: delete py_gxsm_remote_console.");
                        delete py_gxsm_remote_console;
                } else {
                        // python thread still alive and referencing the console object -- do not free it under its feet,
                        // intentionally leaked, process is about to exit / plugin unloaded.
                        g_warning ("Pyremote: python thread still busy, not deleting console object.");
                }
        }
        py_gxsm_remote_console = NULL;


        if (gxsm_new_instance){
                PI_DEBUG_GM(DBG_L1, "Skipping pyremote PySHM cleanup -- gxsm4 started a alternate instance (-s).\n");
                return;
        }

        // Cleanup PySHM external interface
        PySHMServer_Run (NULL); // cleanup and exit PySHM server (close SHM)
}

