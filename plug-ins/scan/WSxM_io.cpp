/* -*- Mode: C++; indent-tabs-mode: nil; c-basic-offset: 8 c-style: "K&R" -*- */

/* Gnome gxsm - Gnome X Scanning Microscopy
 * universal STM/AFM/SARLS/SPALEED/... controlling and
 * data analysis software
 *
 * Gxsm Plugin Name: WSxM_io.C
 * ========================================
 * 
 * Copyright (C) 2001 The Free Software Foundation
 *
 * Authors: Thorsten Wagner <linux@ventiotec.com> 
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
% PlugInDocuCaption: Import/export for WSxM Nanotec Electronica SPM data
% PlugInName: WSxM_io
% PlugInAuthor: Thorsten Wagner
% PlugInAuthorEmail: stm@users.sf.net
% PlugInMenuPath: File/Import/WSxM
% PlugInStatus: needs-review
% PlugInReviewed: 2026-12-22

% PlugInDescription
Import and export of the WSxM data format (Nanotec Electronica, topography files \file{.top}).

% PlugInUsage
Call it from \GxsmMenu{File/Import/WSxM} or \GxsmMenu{File/Export/WSxM}. A normal open or
drag and drop action also imports WSxM files automatically (extension \file{.top}).

\pifield{Export}
The export writes the \file{.top} file directly (since 2026-12-22; the external \cmd{nc2top} converter and its
temporary \file{.nc} file are no longer needed). It saves the current layer of the active scan as a 16 bit
WSxM topography image: the data range $[z_{\min}, z_{\max}]$ is mapped onto $[-32768, 32767]$,
\[ n = \operatorname{round}\!\left(\frac{z - z_{\min}}{z_{\max} - z_{\min}}\cdot 65535\right) - 32768, \]
and the header gives \texttt{Z Amplitude} $= z_{\max} - z_{\min}$ in the channel unit, \texttt{Maximum} and
\texttt{Minimum}, the scan size (\texttt{X/Y Amplitude}), offset, rotation, bias, current set point, the scan
comment and the instrument type. Data are little endian and point mirrored at the image centre, as WSxM expects.

\pifield{Import}
The import reads 16 bit (default), \texttt{float} or \texttt{double} images. It takes the scan size from
\texttt{X/Y Amplitude} and scales 16 bit data with \texttt{Z Amplitude} and \texttt{Minimum}; lengths given in
nm, pm or \textmu m are converted to \AA.

% OptPlugInRefs
\GxsmWebLink{www.nanotec.es}

% OptPlugInKnownBugs
Only the current layer and time frame are exported; WSxM movies (\file{.mpp}) and CITS spectroscopy images
(\file{.gsi}) are not written (the old \cmd{nc2top} converter could). The import ignores the WSxM image
processes list. Export and the new import scaling were tested offline only (2026-12-22): please check one file
in WSxM.

% OptPlugInNotes
The plug-in has nothing to configure any more. DnD and URL drops are not tested.

% EndPlugInDocuSection
 * -------------------------------------------------------------------------------- 
 */

#include <gtk/gtk.h>
#include "config.h"
#include "plugin.h"
#include "dataio.h"
#include "glbvars.h"
#include "xsmtypes.h"
#include "surface.h"

#include "WSxM_header.h"                // File distributed with WSxM to make header of data 

// includes obviously not longer needed, 15.11.2009 Thorsten Wagner (STM)
//#include "action_id.h"
//#include <linux/coff.h>
//#include "plug-ins/hard/sranger_hwi.h"
//#include <netcdf.hh>                    // used to read additional data from original file

#define WSXM_MAXCHARS 1000
#define IS_PICO_AMP 100      // Check whether saving as pico is more suitable

using namespace std;


// Plugin Prototypes
static void WSxM_im_export_init (void);
static void WSxM_im_export_query (void);
static void WSxM_im_export_about (void);
static void WSxM_im_export_configure (void);
static void WSxM_im_export_cleanup (void);

static void WSxM_im_export_filecheck_load_callback (gpointer data );
static void WSxM_im_export_filecheck_save_callback (gpointer data );

static void WSxM_im_export_import_callback (GSimpleAction *simple, GVariant *parameter, gpointer user_data);
static void WSxM_im_export_export_callback (GSimpleAction *simple, GVariant *parameter, gpointer user_data);

// Fill in the GxsmPlugin Description here
GxsmPlugin WSxM_im_export_pi = {
        NULL,                   // filled in and used by Gxsm, don't touch !
        NULL,                   // filled in and used by Gxsm, don't touch !
        0,                      // filled in and used by Gxsm, don't touch !
        NULL,                   // The Gxsm-App Class Ref.pointer (called "gapp" in Gxsm) is 
        // filled in here by Gxsm on Plugin load, 
        // just after init() is called !!!
        "WSxM-ImExport", 	  // Plugins Name, CodeStly is like: Name-M1S|M2S-BG|F1D|F2D|ST|TR|Misc
        NULL,		   	  // Plugin's Category - used to autodecide on Pluginloading or ignoring -- NULL: always
        g_strdup ("Im/Export of WSxM file format by Nanotec.es."), // Description, is shown by PluginViewer (Plugin: listplugin, Tools->Plugin Details)
        "Thorsten Wagner (ventiotec (R) Dolega und Wagner, Andreas Sonntag",	  // Author(s)/* Gnome gxsm - Gnome X Scanning Microscopy
        "file-import-section,file-export-section", // sep. im/export menuentry path by comma!
        N_("WSxM,WSxM"), // menu entry (same for both)
        N_("WSxM import,WSxM export"), // short help for menu entry
        N_("WSxM data file import and export filter.\n WSxM is a powerful data manipulation program for spm data. \n Visit for more details www.nanotec.es!"),
        NULL,          // error msg, plugin may put error status msg here later
        NULL,          // Plugin Status, managed by Gxsm, plugin may manipulate it too
        WSxM_im_export_init,  
        WSxM_im_export_query,  
        // about-function, can be "NULL"
        // can be called by "Plugin Details"
        WSxM_im_export_about,
        // configure-function, can be "NULL"
        // can be called by "Plugin Details"
        WSxM_im_export_configure,
        // run-function, can be "NULL", if non-Zero and no query defined, 
        // it is called on menupath->"plugin"
        NULL,
        // cleanup-function, can be "NULL"
        // called if present at plugin removal
        WSxM_im_export_import_callback, // direct menu entry callback1 or NULL
        WSxM_im_export_export_callback, // direct menu entry callback2 or NULL

        WSxM_im_export_cleanup
};

// Text used in Aboutbox, please update!!
static const char *about_text = N_("Gxsm file import/export plugin for WSxM files\n\n"
                                   "Reads and writes WSxM topography files (.top) directly\n"
                                   "(no external nc2top converter needed since 2026-12-22)."
                                   );

static const char *file_mask = "*.top";


// Symbol "get_gxsm_plugin_info" is resolved by dlsym from Gxsm, used to get Plugin's info!! 
// Essential Plugin Function!!
GxsmPlugin *get_gxsm_plugin_info ( void ){ 
        WSxM_im_export_pi.description = g_strdup_printf(N_("Gxsm WSxM import/export plugin %s"), VERSION);
        return &WSxM_im_export_pi; 
}

// Query Function, installs Plugin's in File/Import and Export Menupaths!
// ----------------------------------------------------------------------
// Import Menupath is "File/Import/WSxM import"
// Export Menupath is "File/Export/WSxM import"
// ----------------------------------------------------------------------
// !!!! make sure the "WSxM_im_export_cleanup()" function (see below) !!!!
// !!!! removes the correct menuentries !!!!

static void WSxM_im_export_query(void)
{
	if(WSxM_im_export_pi.status) g_free(WSxM_im_export_pi.status); 
	WSxM_im_export_pi.status = g_strconcat (
                                                N_("Plugin query has attached "),
                                                WSxM_im_export_pi.name, 
                                                N_(": File IO Filters are ready to use"),
                                                NULL);
	
        // register this plugins filecheck functions with Gxsm now!
        // This allows Gxsm to check files from DnD, open, 
        // and cmdline sources against all known formats automatically - no explicit im/export is necessary.
	WSxM_im_export_pi.app->ConnectPluginToLoadFileEvent (WSxM_im_export_filecheck_load_callback);
	WSxM_im_export_pi.app->ConnectPluginToSaveFileEvent (WSxM_im_export_filecheck_save_callback);
}


// 5.) Start here with the plugins code, vars def., etc.... here.
// ----------------------------------------------------------------------
//


// init-Function
static void WSxM_im_export_init(void)
{
        PI_DEBUG (DBG_L2, "WSxM Import/Export Plugin Init" );
}

// about-Function
static void WSxM_im_export_about(void)
{
        const gchar *authors[] = { WSxM_im_export_pi.authors, NULL};
        gtk_show_about_dialog (NULL,
                               "program-name",  WSxM_im_export_pi.name,
                               "version", VERSION,
                               "license", GTK_LICENSE_GPL_3_0,
                               "comments", about_text,
                               "authors", authors,
                               NULL
                               );
}

// configure-Function
// 2026-12-22: the export writes .top files directly (nc2top converter path and temp .nc option removed)
static void WSxM_im_export_configure(void)
{
        if(WSxM_im_export_pi.app)
                WSxM_im_export_pi.app->message("WSxM Import/Export Plugin:\n"
                                                "nothing to configure. The export writes WSxM .top files directly\n"
                                                "(current layer, 16 bit, Z range and scan parameters in the header).");
}

// cleanup-Function, make sure the Menustrings are matching those above!!!
static void WSxM_im_export_cleanup(void)
{
#if 0
	gchar **path  = g_strsplit (WSxM_im_export_pi.menupath, ",", 2);
	gchar **entry = g_strsplit (WSxM_im_export_pi.menuentry, ",", 2);

	gchar *tmp = g_strconcat (path[0], entry[0], NULL);
	gnome_app_remove_menus (GNOME_APP (WSxM_im_export_pi.app->getApp()), tmp, 1);
	g_free (tmp);

	tmp = g_strconcat (path[1], entry[1], NULL);
	gnome_app_remove_menus (GNOME_APP (WSxM_im_export_pi.app->getApp()), tmp, 1);
	g_free (tmp);

	g_strfreev (path);
	g_strfreev (entry);
#endif
	PI_DEBUG (DBG_L2, "Plugin Cleanup done.");
}


/* --------------------------------------------------------------------------------
   make a new derivate of the base class "Dataio"
   definition of all used function for im- and export
   --------------------------------------------------------------------------------*/

class WSxM_ImExportFile : public Dataio{
public:
        WSxM_ImExportFile(Scan *s, const char *n) : Dataio(s,n){ };
        virtual FIO_STATUS Read(xsm::open_mode mode=xsm::open_mode::replace);
        virtual FIO_STATUS Write();
private:
        FIO_STATUS WSxMRead(const char *fname);
        void WriteInLowEndian (const void *buffer, FILE *stream);
        void SetUnit(gchar* sValue, gchar* sUnit, double dValae, double dFactor=1.0);
        void ReplaceChar(char *string, char oldpiece=',', char newpiece='.');
        void SeparateLine(char *sInput, char *sOutput, char cSeparator=10);
        void ClearString(char *sInput);
};

// d2d import :=)
// 2026-12-22: parse a WSxM header value like "123.45 nm" or "1.2 \xc5" (Latin-1 Angstrom sign).
// Returns the value; lengths are returned in Angstrom (*is_len = TRUE). fac (optional) gets the factor
// from the header unit to the returned unit.
static double wsxm_value_to_AA (const char *s, gboolean *is_len, double *fac){
        gchar *t = g_strdup (s);
        for (gchar *c=t; *c; ++c) if (*c == ',') *c = '.';
        gchar *end = NULL;
        double v = g_ascii_strtod (t, &end);
        double f = 1.;
        gboolean len = FALSE;
        const gchar *u = end ? end : "";
        while (*u == ' ') ++u;
        if (!strncmp (u, "nm", 2))                                        { f = 10.;    len = TRUE; }
        else if (!strncmp (u, "pm", 2))                                   { f = 0.01;   len = TRUE; }
        else if (!strncmp (u, "um", 2) || !strncmp (u, "\xb5m", 2) || !strncmp (u, "\xc2\xb5m", 3)) { f = 1e4; len = TRUE; }
        else if (!strncmp (u, "\xc5", 1) || !strncmp (u, "\xc3\x85", 2) || !strcmp (u, "A") || !strncmp (u, "A ", 2) || !strncmp (u, "AA", 2)) { f = 1.; len = TRUE; }
        g_free (t);
        if (is_len) *is_len = len;
        if (fac) *fac = f;
        return v * f;
}

FIO_STATUS WSxM_ImExportFile::Read(xsm::open_mode mode){
	FIO_STATUS ret;
	gchar *fname=NULL;

	fname = (gchar*)name;

	// name should have at least 4 chars: ".ext"
	if (fname == NULL || strlen(fname) < 4)
		return  FIO_NOT_RESPONSIBLE_FOR_THAT_FILE;
 
	// check for file exists and is OK !
	// else open File Dlg
	ifstream f;
	f.open(fname, ios::in);
	if(!f.good()){
		PI_DEBUG (DBG_L2, "Error: Can't open file!" );
		return status=FIO_OPEN_ERR;
	}
	f.close();

	// Check all known File Types:
	
	// WSxM ".top" type?
	if ((ret=WSxMRead (fname)) !=  FIO_NOT_RESPONSIBLE_FOR_THAT_FILE)
		return ret;

	return  FIO_NOT_RESPONSIBLE_FOR_THAT_FILE;
}


/*----------------------------------------------------------------------
  import WSxM file format
  ----------------------------------------------------------------------*/

FIO_STATUS WSxM_ImExportFile::WSxMRead(const char *fname){
	// Am I resposible for that file, is it a "top" format ?
	if (strncmp(fname+strlen(fname)-4,".top",4))
		return FIO_NOT_RESPONSIBLE_FOR_THAT_FILE;
	
	// feel free to do a more sophisticated file type check...
	PI_DEBUG (DBG_L2, "WSXM_IO_read: It's a WSxM File!" );
	// initialize variables first
	// file name
	char *szSourceFileName = (gchar *)fname;
	// file pointer
	FILE *pSourceFile = NULL;
	// header
	WSxM_HEADER header;
	
	// parameter for opening binary data
	// set 1 for UNIX and 0 otherwise  
	int bUnixEnv = 1;  
	// the header is ASCII. So opening the header in text mode
	pSourceFile = fopen (szSourceFileName, "rt");
	if (pSourceFile==NULL){
		return FIO_OPEN_ERR;
        }
	// initializing Header for read
	HeaderInit (&header);
	HeaderRead (&header,pSourceFile);

	// close file and open it again in binary mode
	fclose (pSourceFile);   // 2026-12-22: the text mode handle was never closed
	pSourceFile = fopen (szSourceFileName,"rb");
	if (pSourceFile == NULL){
		HeaderDestroy (&header);
		return FIO_OPEN_ERR;
        }


        int iCol, iRow, iNumCols, iNumRows;

	iNumCols = (int) HeaderGetAsNumber (&header, IMAGE_HEADER_GENERAL_INFO, IMAGE_HEADER_GENERAL_INFO_NUM_COLUMNS);
	iNumRows = (int) HeaderGetAsNumber (&header, IMAGE_HEADER_GENERAL_INFO, IMAGE_HEADER_GENERAL_INFO_NUM_ROWS);
	if (iNumCols < 1 || iNumRows < 1){
		HeaderDestroy (&header);
		fclose (pSourceFile);
		return FIO_INVALID_FILE;
	}

	// 2026-12-22: use the header scaling (X/Y Amplitude, Z Amplitude, Minimum) and data type
	// (short (default), float or double); lengths are converted to Angstrom.
	char szValue[WSXM_MAXCHARS];
	int bytes = 2;
	gboolean is_double = FALSE, is_float = FALSE;
	if (HeaderGetAsString (&header, IMAGE_HEADER_GENERAL_INFO, IMAGE_HEADER_GENERAL_INFO_DATA_TYPE, szValue) == 0){
		if (!g_ascii_strncasecmp (szValue, "double", 6)) { is_double = TRUE; bytes = 8; }
		else if (!g_ascii_strncasecmp (szValue, "float", 5)) { is_float = TRUE; bytes = 4; }
	}
	gboolean z_is_len = FALSE, x_is_len = FALSE, y_is_len = FALSE;
	double z_fac = 1.;   // multiplier from the header unit to the GXSM unit (Angstrom for lengths)
	double zamp = 0., rx = iNumCols, ry = iNumRows, zmin = 0.;
	if (HeaderGetAsString (&header, IMAGE_HEADER_GENERAL_INFO, IMAGE_HEADER_GENERAL_INFO_Z_AMPLITUDE, szValue) == 0)
		zamp = wsxm_value_to_AA (szValue, &z_is_len, &z_fac);
	if (HeaderGetAsString (&header, IMAGE_HEADER_CONTROL, IMAGE_HEADER_CONTROL_X_AMPLITUDE, szValue) == 0){
		double v = wsxm_value_to_AA (szValue, &x_is_len, NULL);
		if (x_is_len && v > 0.) rx = v;
	}
	if (HeaderGetAsString (&header, IMAGE_HEADER_CONTROL, IMAGE_HEADER_CONTROL_Y_AMPLITUDE, szValue) == 0){
		double v = wsxm_value_to_AA (szValue, &y_is_len, NULL);
		if (y_is_len && v > 0.) ry = v;
	}
	if (HeaderGetAsString (&header, IMAGE_HEADER_MISC_INFO, IMAGE_HEADER_MISC_INFO_MINIMUM, szValue) == 0)
		zmin = g_ascii_strtod (szValue, NULL) * z_fac;   // plain number in the Z Amplitude unit

        scan->mem2d->Resize (iNumCols, iNumRows, ZD_FLOAT);
        scan->data.s.nx = iNumCols;
        scan->data.s.ny = iNumRows;
	scan->data.s.ntimes  = 1;
	scan->data.s.nvalues = 1;

  	/* Set the position of file pointer after the image header */
	fseek (pSourceFile, -(long)iNumCols*iNumRows*bytes, SEEK_END);

	/* Reads a point from the source file and writes it to the memory (little endian data, point mirrored) */
	for (iRow=0; iRow<iNumRows; iRow++)
                for (iCol=0; iCol<iNumCols; iCol++){
                        unsigned char b[8];
                        if (fread (b, 1, bytes, pSourceFile) != (size_t)bytes) break;
                        double z;
                        if (is_double){
                                double d; memcpy (&d, b, 8); z = d * z_fac;
                        } else if (is_float){
                                float d; memcpy (&d, b, 4); z = d * z_fac;
                        } else {
                                short raw = (short)(b[0] | (b[1] << 8));
                                z = zamp > 0. ? zmin + ((double)raw + 32768.) / 65535. * zamp : (double)raw;
                        }
                        scan->mem2d->PutDataPkt (z, iNumCols-iCol-1, iNumRows-iRow-1);
                }
	if (z_is_len){
		UnitObj *u = main_get_gapp()->xsm->MakeUnit ("AA", "Z");
		scan->data.SetZUnit (u);
		delete u;
	}
	PI_DEBUG (DBG_L2, "WSXM_IO_read: Data has been read succesfully!\n");
	// put some usefull values in the ui structure
	if(getlogin()){
		scan->data.ui.SetUser (getlogin());
	}
	else{
		scan->data.ui.SetUser ("unkonwn user");
	}
	time_t t; // Scan - set timestamp 
	time(&t);
	gchar *tmp;
	tmp = g_strconcat ((ctime(&t)), "(Imported)", NULL);
	scan->data.ui.SetDateOfScan (tmp);
	g_free (tmp);
	scan->data.ui.SetName (fname);
	scan->data.ui.SetOriginalName (fname);
	scan->data.ui.SetType (is_double ? "WSxM Type: DOUBLE " : is_float ? "WSxM Type: FLOAT " : "WSxM Type: SHORT ");
	tmp = g_strconcat (scan->data.ui.comment,
			   "Imported by gxsm WSxM import plugin from:\n",
			   fname,
			   NULL);
	scan->data.ui.SetComment (tmp);
	g_free (tmp);

	// scan geometry from the header (pixels if the header has no length units)
	scan->data.s.rx = rx;
	scan->data.s.ry = ry;
	scan->data.s.dx = rx / scan->data.s.nx;
	scan->data.s.dy = ry / scan->data.s.ny;
	scan->data.s.dz = 1;
	scan->data.s.x0 = 0;
	scan->data.s.y0 = 0;
	scan->data.s.alpha = 0;
	scan->mem2d->data->MkYLookup(scan->data.s.y0, scan->data.s.y0+scan->data.s.ry);
	scan->mem2d->data->MkXLookup(scan->data.s.x0+scan->data.s.rx/2., scan->data.s.x0-scan->data.s.rx/2.);

	// be nice and reset this to some defined state
	scan->data.display.z_high       = 1e3;
	scan->data.display.z_low        = 1.;

	// set the default view parameters
	scan->data.display.bright = 32.;
	scan->data.display.contrast = 1.0;
	
	/* Header destruction */
	HeaderDestroy (&header);
	/* Close the files */
	fclose (pSourceFile);
	// WSxM read done.
	return FIO_OK; 
}


/*----------------------------------------------------------------------
  export WSxM file format
  ----------------------------------------------------------------------*/

FIO_STATUS WSxM_ImExportFile::Write(){
	// 2026-12-22: native WSxM .top writer (replaces the external nc2top converter, which used the retired
	// netCDF C++ legacy API). Writes the current layer (time frame 0) as 16 bit WSxM topography file:
	// ASCII header (WSxM_header.cpp) + little endian int16 data. The data range [min, max] is mapped onto
	// [-32768, 32767]; "Z Amplitude" = max - min in the channel unit, as WSxM expects for short data.
	const gchar *fname;
	if(strlen(name)>0)
		fname = (const char*)name;
	else
		fname = main_get_gapp()->file_dialog("File Export: WSxM type"," ","*.top","","WSxM write");
	if (fname == NULL) return FIO_NO_NAME;

	// check if we like to handle this
	if (strlen(fname) < 4 || strncmp(fname+strlen(fname)-4,".top",4))
		return FIO_NOT_RESPONSIBLE_FOR_THAT_FILE;

	Mem2d *m = scan->mem2d;
	const int nx = m->GetNx ();
	const int ny = m->GetNy ();
	if (nx < 1 || ny < 1)
		return FIO_WRITE_ERR;

	double lo = m->GetDataPkt (0, 0), hi = lo;
	for (int y=0; y<ny; ++y)
		for (int x=0; x<nx; ++x){
			double v = m->GetDataPkt (x, y);
			if (v < lo) lo = v;
			if (v > hi) hi = v;
		}
	const double dz   = scan->data.s.dz;
	const double span = hi > lo ? hi - lo : 1.;

	const gchar *zalias = (scan->data.Zunit && scan->data.Zunit->Alias ()) ? scan->data.Zunit->Alias () : "1";
	const gboolean is_length = !strcmp (zalias, "AA") || !strcmp (zalias, "nm") || !strcmp (zalias, "um");

	WSxM_HEADER header;
	HeaderInit (&header);
	gchar buf[WSXM_MAXCHARS];

	// General Info
	snprintf (buf, WSXM_MAXCHARS, "%s", is_length ? "TOPO"
		  : (scan->data.Zunit && scan->data.Zunit->Label ()) ? scan->data.Zunit->Label () : "DATA");
	HeaderAddValue (&header, IMAGE_HEADER_GENERAL_INFO, IMAGE_HEADER_GENERAL_INFO_ACQ_CHANNEL, buf);
	snprintf (buf, WSXM_MAXCHARS, "%s", strlen (xsmres.InstrumentType) ? xsmres.InstrumentType : "STM");
	HeaderAddValue (&header, IMAGE_HEADER_GENERAL_INFO, IMAGE_HEADER_GENERAL_INFO_HEAD_TYPE, buf);
	snprintf (buf, WSXM_MAXCHARS, "%d", nx);
	HeaderAddValue (&header, IMAGE_HEADER_GENERAL_INFO, IMAGE_HEADER_GENERAL_INFO_NUM_COLUMNS, buf);
	snprintf (buf, WSXM_MAXCHARS, "%d", ny);
	HeaderAddValue (&header, IMAGE_HEADER_GENERAL_INFO, IMAGE_HEADER_GENERAL_INFO_NUM_ROWS, buf);
	ClearString (buf); SetUnit (buf, (gchar*)zalias, (hi-lo)*dz); ReplaceChar (buf);
	HeaderAddValue (&header, IMAGE_HEADER_GENERAL_INFO, IMAGE_HEADER_GENERAL_INFO_Z_AMPLITUDE, buf);

	// Miscellaneous
	snprintf (buf, WSXM_MAXCHARS, "%f", hi*dz); ReplaceChar (buf);
	HeaderAddValue (&header, IMAGE_HEADER_MISC_INFO, IMAGE_HEADER_MISC_INFO_MAXIMUM, buf);
	snprintf (buf, WSXM_MAXCHARS, "%f", lo*dz); ReplaceChar (buf);
	HeaderAddValue (&header, IMAGE_HEADER_MISC_INFO, IMAGE_HEADER_MISC_INFO_MINIMUM, buf);
	if (scan->data.ui.comment && strlen (scan->data.ui.comment)){
		snprintf (buf, WSXM_MAXCHARS-8, "%s", scan->data.ui.comment);
		for (gchar *c=buf; *c; ++c) if (*c=='\n' || *c=='\r') *c=' ';   // one header line
		HeaderAddValue (&header, IMAGE_HEADER_MISC_INFO, IMAGE_HEADER_MISC_INFO_COMMENTS, buf);
	}
	snprintf (buf, WSXM_MAXCHARS, "GXSM4 WSxM_io %s", VERSION);
	HeaderAddValue (&header, IMAGE_HEADER_MISC_INFO, IMAGE_HEADER_MISC_INFO_SAVEDWITH, buf);

	// Control
	ClearString (buf); SetUnit (buf, (gchar*)"AA", scan->data.s.rx); ReplaceChar (buf);
	HeaderAddValue (&header, IMAGE_HEADER_CONTROL, IMAGE_HEADER_CONTROL_X_AMPLITUDE, buf);
	ClearString (buf); SetUnit (buf, (gchar*)"AA", scan->data.s.ry); ReplaceChar (buf);
	HeaderAddValue (&header, IMAGE_HEADER_CONTROL, IMAGE_HEADER_CONTROL_Y_AMPLITUDE, buf);
	ClearString (buf); SetUnit (buf, (gchar*)"AA", scan->data.s.x0); ReplaceChar (buf);
	HeaderAddValue (&header, IMAGE_HEADER_CONTROL, IMAGE_HEADER_CONTROL_X_OFFSET, buf);
	ClearString (buf); SetUnit (buf, (gchar*)"AA", scan->data.s.y0); ReplaceChar (buf);
	HeaderAddValue (&header, IMAGE_HEADER_CONTROL, IMAGE_HEADER_CONTROL_Y_OFFSET, buf);
	ClearString (buf);
	if (scan->data.s.Current > -9.999e10)
		SetUnit (buf, (gchar*)"nA", scan->data.s.Current);
	else if (scan->data.s.SetPoint > -9.999e10)
		SetUnit (buf, (gchar*)"V", scan->data.s.SetPoint);
	else
		SetUnit (buf, (gchar*)"V", 0.0);
	ReplaceChar (buf);
	HeaderAddValue (&header, IMAGE_HEADER_CONTROL, IMAGE_HEADER_CONTROL_SET_POINT, buf);
	ClearString (buf); SetUnit (buf, (gchar*)"V", scan->data.s.Bias > -9.999e10 ? scan->data.s.Bias : 0.); ReplaceChar (buf);
	HeaderAddValue (&header, IMAGE_HEADER_CONTROL, IMAGE_HEADER_CONTROL_BIAS, buf);
	snprintf (buf, WSXM_MAXCHARS, "1.0");
	HeaderAddValue (&header, IMAGE_HEADER_CONTROL, IMAGE_HEADER_CONTROL_Z_GAIN, buf);
	snprintf (buf, WSXM_MAXCHARS, "%g %c", scan->data.s.alpha, 176); ReplaceChar (buf);  // Latin-1 degree sign, as WSxM
	HeaderAddValue (&header, IMAGE_HEADER_CONTROL, IMAGE_HEADER_CONTROL_ROTATION, buf);

	// write header (ASCII), then the binary data
	FILE *f = fopen (fname, "wt");
	if (!f){
		HeaderDestroy (&header);
		return FIO_OPEN_ERR;
	}
	HeaderWrite (&header, f);
	HeaderDestroy (&header);
	fclose (f);

	f = fopen (fname, "ab");
	if (!f)
		return FIO_OPEN_ERR;
	// WSxM stores the image point mirrored at the centre (as the reader below and nc2top did)
	for (int y=0; y<ny; ++y)
		for (int x=0; x<nx; ++x){
			double v = (m->GetDataPkt (nx-1-x, ny-1-y) - lo) / span * 65535. - 32768.;
			long iv = lround (v);
			if (iv < -32768) iv = -32768;
			if (iv >  32767) iv =  32767;
			unsigned short u = (unsigned short)(short)iv;
			unsigned char le[2] = { (unsigned char)(u & 0xff), (unsigned char)(u >> 8) };   // little endian
			fwrite (le, 1, 2, f);
		}
	int err = ferror (f);
	fclose (f);
	return err ? FIO_WRITE_ERR : FIO_OK;
}


/*----------------------------------------------------------------------
  WriteInLowEndian: Write binary data in PC style (Windows compatible)
  ----------------------------------------------------------------------*/

void WSxM_ImExportFile::WriteInLowEndian(const void *buffer, FILE *stream)
{
        fwrite (&((char*)buffer)[0],sizeof (char),1,stream);
        fwrite (&((char*)buffer)[1],sizeof (char),1,stream);
        // PI_DEBUG (DBG_L2, "Write in low endian style");
	
}

/*----------------------------------------------------------------------
  SetUnit: Adds Unit to String
  ----------------------------------------------------------------------*/
void WSxM_ImExportFile::SetUnit(gchar* sValue, gchar* sUnit, double dValue, double dFactor)
{// Global unit table declared in xsm.C
        UnitsTable *UnitPtr = XsmUnitsTable;					             
        gchar prec_str[WSXM_MAXCHARS];
        gchar *finalUnit;
        dValue=dValue*dFactor; // Use dFactor for scalling
        // Checking for the correct unit of the tunneling current, because WSxM only acceptes 2 decimals
        if(!strcmp(sUnit,"nA"))
                {
                        if(((int)(dValue * IS_PICO_AMP)) == 0)
                                {// better use pA
                                        finalUnit = g_strdup("pA");
                                }
                        else
                                {// use standard unit
                                        finalUnit = g_strdup(sUnit);
                                }	
                }
        else
                finalUnit = g_strdup(sUnit);		
   
   	
        // handling the Arc Unit
        if(!strcmp(finalUnit,"Deg"))
                {
                        snprintf(sValue,WSXM_MAXCHARS,"%g %c",dValue / UnitPtr->fac, 176);   
                        g_free(finalUnit);
                        return;
                }
  
        //check if a global unit alias exists
        for(;UnitPtr->alias;UnitPtr++)				      						
                if(!strcmp(finalUnit,UnitPtr->alias))
                        break;
 
        g_free(finalUnit);
        if(!UnitPtr->alias)
                {// Default: digital units
                        snprintf(sValue,WSXM_MAXCHARS,"%g", dValue);
                        PI_DEBUG(DBG_L2,"Data will be saved in digital units");
                }
        else
                {// substituting A with 197
                        if(!strcmp(UnitPtr->alias,"AA"))
                                {// angstrom need an extra handling
                                        snprintf(prec_str,WSXM_MAXCHARS,"%%%s %%c",UnitPtr->prec2);
                                        snprintf(sValue,WSXM_MAXCHARS,prec_str,dValue / UnitPtr->fac,197);  
                                        return;
                                }
                        else {
                                snprintf(prec_str,WSXM_MAXCHARS,"%%%s %%s",UnitPtr->prec2);
                                snprintf(sValue,WSXM_MAXCHARS,prec_str,dValue / UnitPtr->fac, UnitPtr->s);	
                        }
                }
}

/*----------------------------------------------------------------------
  ReplaceChar: Replaces A Char Within A String
  Default: Replacing ',' by '.'
  ----------------------------------------------------------------------*/
void WSxM_ImExportFile::ReplaceChar(char *string, char oldpiece, char newpiece)
{
        for (;*string;string++)
                {
                        if (*string==oldpiece) *string=newpiece;
                }
}

/*----------------------------------------------------------------------
  SeparateLine: Separates Lines vom sInput to sOutput
  Default Separator is '\n'
  ----------------------------------------------------------------------*/

void WSxM_ImExportFile::SeparateLine(char *sInput, char *sOutput, char cSeparator)
{
	for (;*sInput;sInput++)
                {
                        if (*sInput==cSeparator) {
                                break;
                        }
                        else {
                                strncat(sOutput,sInput,1);
                        }
                }
}

/*----------------------------------------------------------------------
  ClearString: Fills string with  \0
  ----------------------------------------------------------------------*/
void WSxM_ImExportFile::ClearString(char *sInput){
	for( int i = 0; i < WSXM_MAXCHARS; i++){
		sInput[i]=0;
	}
}
// Plugin's Notify Cb's, registered to be called on file load/save to check file
// return via filepointer, it is set to Zero or passed as Zero if file has been processed!
// That's all fine, you should just change the Text Stings below...


static void WSxM_im_export_filecheck_load_callback (gpointer data ){
	gchar **fn = (gchar**)data;
	if (*fn){
		PI_DEBUG (DBG_L2, "Check File: WSxM_im_export_filecheck_load_callback called with >"
                          << *fn << "<" );

		Scan *dst = main_get_gapp()->xsm->GetActiveScan();
		if(!dst){ 
			main_get_gapp()->xsm->ActivateFreeChannel();
			dst = main_get_gapp()->xsm->GetActiveScan();
		}
		WSxM_ImExportFile fileobj (dst, *fn);

		FIO_STATUS ret = fileobj.Read(); 
		if (ret != FIO_OK){ 
			// I'am responsible! (But failed)
			if (ret != FIO_NOT_RESPONSIBLE_FOR_THAT_FILE)
				*fn=NULL;
			// no more data: remove allocated and unused scan now, force!
                        //			main_get_gapp()->xsm->SetMode(-1, ID_CH_M_OFF, TRUE); 
			PI_DEBUG (DBG_L2, "Read Error " << ((int)ret) << "!!!!!!!!" );
		}else{
			// got it!
			*fn=NULL;

			// Now update gxsm main window data fields
			main_get_gapp()->xsm->ActiveScan->GetDataSet(main_get_gapp()->xsm->data);
			main_get_gapp()->spm_update_all();
			dst->draw();
		}
	}else{
		PI_DEBUG (DBG_L2, "WSxM_im_export_filecheck_load: Skipping" );
	}
}

static void WSxM_im_export_filecheck_save_callback (gpointer data ){
	gchar **fn = (gchar**)data;
	if (*fn){
		Scan *src;
		PI_DEBUG (DBG_L2, "Check File: WSxM_im_export_filecheck_save_callback called with >"
                          << *fn << "<" );

		WSxM_ImExportFile fileobj (src = main_get_gapp()->xsm->GetActiveScan(), *fn);

		FIO_STATUS ret;
		ret = fileobj.Write(); 

		if(ret != FIO_OK){
			// I'am responsible! (But failed)
			if (ret != FIO_NOT_RESPONSIBLE_FOR_THAT_FILE)
				*fn=NULL;
			PI_DEBUG (DBG_L2, "Write Error " << ((int)ret) << "!!!!!!!!" );
		}else{
			// write done!
			*fn=NULL;
		}
	}else{
		PI_DEBUG (DBG_L2, "WSxM_im_export_filecheck_save: Skipping >" << *fn << "<" );
	}
}

// Menu Call Back Function

static void WSxM_im_export_import_callback (GSimpleAction *simple, GVariant *parameter, gpointer user_data){
	gchar **help = g_strsplit (WSxM_im_export_pi.help, ",", 2);
	gchar *dlgid = g_strconcat (WSxM_im_export_pi.name, "-import", NULL);
	gchar *fn = main_get_gapp()->file_dialog_load (help[0], NULL, file_mask, NULL);
	g_strfreev (help); 
	g_free (dlgid);
	if (fn){
                WSxM_im_export_filecheck_load_callback (&fn );
                g_free (fn);
	}
}

static void WSxM_im_export_export_callback (GSimpleAction *simple, GVariant *parameter, gpointer user_data){
	gchar **help = g_strsplit (WSxM_im_export_pi.help, ",", 2);
	gchar *dlgid = g_strconcat (WSxM_im_export_pi.name, "-export", NULL);
	gchar *fn = main_get_gapp()->file_dialog_save (help[1], NULL, file_mask, NULL);
	g_strfreev (help); 
	g_free (dlgid);
	if (fn){
                WSxM_im_export_filecheck_save_callback (&fn );
                g_free (fn);
	}
}
