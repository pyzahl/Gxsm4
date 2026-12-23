/* Gnome gxsm - Gnome X Scanning Microscopy
 * universal STM/AFM/SARLS/SPALEED/... controlling and
 * data analysis software
 *
 * THIS FILE IS FOR AUTOMATIC DOCUMENTATION ONLY 
 * --> may used later for the correspondig real PlugIn!
 *
 * Copyright (C) 1999 The Free Software Foundation
 *
 * Authors: Percy Zahl <zahl@fkp.uni-hannover.de>
 * additional features: Andreas Klust <klust@fkp.uni-hannover.de>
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
% PlugInDocuCaption: Line Regression (old core function)
% PlugInName: (DocOnly) LineRegress
% PlugInAuthor: Percy Zahl
% PlugInAuthorEmail: zahl@users.sf.net
% PlugInMenuPath: Math/Background/Line Regression
% PlugInStatus: legacy
% PlugInReviewed: 2026-12-22

% PlugInDescription
This applies the \GxsmEmph{Quick View} representation to the
data. A least squares regression line is calculated for each scan line
on a subset of about 30 points (leaving out 10\,\% of the line at each
end). This line is subtracted from the data to correct for slope and
offset.

% PlugInUsage
This was a core function; it is now provided by the plug-in
\GxsmMenu{Math/Background/Line Regression}.

% OptPlugInSources
The active channel is used as data source.

% OptPlugInDest
The computation result is placed into an existing math channel, else
into a new created math channel.

% OptPlugInNotes
The old core function \GxsmEmph{BgLin1DScan} in
\GxsmFile{core-source/xsmmath.cpp} is disabled (turned into plug-ins).
This page only documents the old function; it is not a plug-in and is
not built.

% OptPlugInHints
Doing it better: try a plane regression! If this works, great!
In case there are offset changes between lines, you can try to get
better results with a following \GxsmMenu{Math/Background/Rm Line Shifts}.
If you have some spikes in your image, try removing those first with
\GxsmMenu{Math/Filter 2D/Despike}.

% EndPlugInDocuSection
 * -------------------------------------------------------------------------------- 
 */
