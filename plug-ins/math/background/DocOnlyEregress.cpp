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
% PlugInDocuCaption: Plane regression (old core function)
% PlugInName: (DocOnly) Eregress
% PlugInAuthor: Percy Zahl
% PlugInAuthorEmail: zahl@users.sf.net
% PlugInMenuPath: Math/Background/E Regression
% PlugInStatus: legacy
% PlugInReviewed: 2026-12-22

% PlugInDescription
The filter calculates a regression plane using a selected rectangular
area and subtracts it from the data.

This is usually the best way to flatten a good SPM scan, because it
keeps the offsets between lines. It allows to select an individual
area of the scan as reference area to be flattened.

% PlugInUsage
This was a core function and has no menu entry any more. Use the
plug-in \GxsmMenu{Math/Background/Plane Regression} instead.

% OptPlugInSources
The active channel is used as data source.

% OptPlugInObjects
A rectangle is needed to select the reference area for the plane
regression.

% OptPlugInDest
The computation result is placed into an existing math channel, else
into a new created math channel.

% OptPlugInNotes
The ''E'' (E Regression) is historic and stands for the German word
\GxsmEmph{Ebene}, meaning plane.

The function \GxsmEmph{BgERegress} still sits in the core file
\GxsmFile{core-source/xsmmath.cpp}, but it is disabled there (turned into
plug-ins). This page only documents the old function; it is not a
plug-in and is not built.

% EndPlugInDocuSection
 * -------------------------------------------------------------------------------- 
 */
