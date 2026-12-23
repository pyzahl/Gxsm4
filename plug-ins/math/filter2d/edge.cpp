/* -*- Mode: C++; indent-tabs-mode: nil; c-basic-offset: 8 c-style: "K&R" -*- */

/* Gnome gxsm - Gnome X Scanning Microscopy
 * universal STM/AFM/SARLS/SPALEED/... controlling and
 * data analysis software
 *
 * plugin_helper reports your answers as
author		=Percy Zahl
email	        	=zahl@users.sf.net
pluginname		=edge
pluginmenuentry 	=Edge
menupath		=Math/Filter 2D/
entryplace		=Filter 2D
shortentryplace	=F2D
abouttext		=Laplace of Gaussian edge detect filter using 2D convolution.
smallhelp		=gaus edge
longhelp		=Gausian edge
 * 
 * Gxsm Plugin Name: edge.C
 * ========================================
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
 * All "% OptPlugInXXX" tags are optional and can be removed or commented in
 * --------------------------------------------------------------------------------
% BeginPlugInDocuSection
% PlugInDocuCaption: Edge (Laplacian of Gaussian)
% PlugInName: edge
% PlugInAuthor: Percy Zahl
% PlugInAuthorEmail: zahl@users.sf.net
% PlugInMenuPath: Math/Filter 2D/Edge
% PlugInStatus: current
% PlugInReviewed: 2026-12-22

% PlugInDescription
An edge enhancing Laplacian of Gaussian (LoG) kernel is calculated and
applied by convolution. For the radius $r$ the kernel size is
$(2s+1)\times(2s+1)$ with $s = 1 + \mathrm{int}(r + 0.9)$, the Gaussian
width is $\sigma = r/2$, and with the kernel sigma factor $f$
(\gui{Krn Sigma}, default 1) $\sigma_1 = f\,\sigma$:
\[ K_{ij} \propto \left( 1 - \frac{i^2+j^2}{2\sigma_1^2}\right)
   e^{-\frac{i^2+j^2}{2\sigma^2}}, \qquad |i|,|j| \le s. \]
This is the negative LoG (positive center). The kernel is normalized to
$|\sum K_{ij}| = 1$ (sign kept; if the sum is zero it is scaled by
$2/(1+\sum|K_{ij}|)$). For $r \le 1$ the kernel is a delta (no change).

% PlugInUsage
Call \GxsmMenu{Math/Filter 2D/Edge}. The dialog \gui{Edge Filter
Configuration} asks for:
\begin{description}
\item[Radius] kernel radius $r$ in pixels (default 5).
\item[Adaptive Threashold] in Z units; 0 (default) disables the
  experimental adaptive mode, which compares the result with a smoothing
  test kernel at decreasing kernel sizes.
\item[Background f0] value used by the zero replace mode.
\item[Zero Replace Mode] 0: none, 1: replace zero values by f0,
  2: auto, replace each zero value by the larger of the nearest non-zero
  values to its left and right (or above and below).
\item[Krn Sigma] factor $f$ for $\sigma_1$, see above.
\item[Ask Again] 1: ask again on the next call, 0: reuse the settings.
\end{description}
If a rectangle object larger than the kernel is selected, only that area
is cropped and filtered.

If the global setting \texttt{math-global-share-variable-radius}
(schema \texttt{org.gnome.gxsm4.global}) is $\ge 0$, it is used as radius
without dialog and reset to $-1$. From a PyRemote script the filter is
called with \cmd{gxsm.action('MATH\_FILTER2D\_Edge')}.

% OptPlugInSources
The active channel is used as data source.

% OptPlugInDest
The computation result is placed into an existing math channel, else
into a new created math channel.

% OptPlugInKnownBugs
The zero replace modes modify the data of the source channel itself.

% EndPlugInDocuSection
 * -------------------------------------------------------------------------------- 
 */

#include <gtk/gtk.h>
#include "config.h"
#include "plugin.h"
#include "../../common/pyremote.h"
#include "glbvars.h"
#include "surface.h"

// Plugin Prototypes
static void edge_init( void );
static void edge_about( void );
static void edge_configure( void );
static void edge_cleanup( void );

static gboolean edge_run_radius(Scan *Src, Scan *Dest);
static void edge_non_interactive( GtkWidget *widget , gpointer pc );

// Define Type of math plugin here, only one line should be commented in!!
#define GXSM_ONE_SRC_PLUGIN__DEF

// Math-Run-Function, use only one of (automatically done :=)
 static gboolean edge_run( Scan *Src, Scan *Dest );

// Fill in the GxsmPlugin Description here
GxsmPlugin edge_pi = {
  NULL,                   // filled in and used by Gxsm, don't touch !
  NULL,                   // filled in and used by Gxsm, don't touch !
  0,                      // filled in and used by Gxsm, don't touch !
  NULL,                   // The Gxsm-App Class Ref.pointer (called "gapp" in Gxsm) is 
                          // filled in here by Gxsm on Plugin load, 
                          // just after init() is called !!!
  // ----------------------------------------------------------------------
  // Plugins Name, CodeStly is like: Name-M1S|M2S-BG|F1D|F2D|ST|TR|Misc
  "edge-"
#ifdef GXSM_ONE_SRC_PLUGIN__DEF
  "M1S"
#else
  "M2S"
#endif
  "-F2D",
  // Plugin's Category - used to autodecide on Pluginloading or ignoring
  // NULL: load, else
  // example: "+noHARD +STM +AFM"
  // load only, if "+noHARD: no hardware" and Instrument is STM or AFM
  // +/-xxxHARD und (+/-INST or ...)
  NULL,
  // Description, is shown by PluginViewer (Plugin: listplugin, Tools->Plugin Details)
  g_strdup("Edge filter (LoG)"),                   
  // Author(s)
  "Percy Zahl",
  // Menupath to position where it is appendet to
  "math-filter2d-section",
  // Menuentry
  N_("Edge"),
  // help text shown on menu
  N_("Edge filter (LoG)"),
  // more info...
  "Edge filter (LoG)",
  NULL,          // error msg, plugin may put error status msg here later
  NULL,          // Plugin Status, managed by Gxsm, plugin may manipulate it too
  // init-function pointer, can be "NULL", 
  // called if present at plugin load
  edge_init,  
  // query-function pointer, can be "NULL", 
  // called if present after plugin init to let plugin manage it install itself
  NULL, // query should be "NULL" for Gxsm-Math-Plugin !!!
  // about-function, can be "NULL"
  // can be called by "Plugin Details"
  edge_about,
  // configure-function, can be "NULL"
  // can be called by "Plugin Details"
  edge_configure,
  // run-function, can be "NULL", if non-Zero and no query defined, 
  // it is called on menupath->"plugin"
  NULL, // run should be "NULL" for Gxsm-Math-Plugin !!!
  // cleanup-function, can be "NULL"
  // called if present at plugin removal
  NULL, // direct menu entry callback1 or NULL
  NULL, // direct menu entry callback2 or NULL

  edge_cleanup
};

// special math Plugin-Strucure, use
// GxsmMathOneSrcPlugin edge_m1s_pi -> "OneSrcMath"

 GxsmMathOneSrcPlugin edge_m1s_pi
 = {
   // math-function to run, see prototype(s) above!!
   edge_run
 };

// Text used in Aboutbox, please update!!
static const char *about_text = N_("Gxsm edge Plugin\n\n"
                                   "Edge filter (LoG) using a 2D convolution.");

// Symbol "get_gxsm_plugin_info" is resolved by dlsym from Gxsm, used to get Plugin's info!! 
// Essential Plugin Function!!
GxsmPlugin *get_gxsm_plugin_info ( void ){ 
  edge_pi.description = g_strdup_printf(N_("Gxsm MathOneArg edge plugin %s"), VERSION);
  return &edge_pi; 
}

// Symbol "get_gxsm_math_one|two_src_plugin_info" is resolved by dlsym from Gxsm, 
// if "get_gxsm_math_one_for_all_vt_plugin_info" is resolved by dlsym from Gxsm for operations on all layers (values) and times, run may get called multiple times!
// used to find out which Math Type the Plugin is!! 

// Essential Math Plugin Function!!

GxsmMathOneSrcPlugin *get_gxsm_math_one_src_for_all_vt_plugin_info( void ) {
  return &edge_m1s_pi; 
}


/* Here we go... */


double       krn_sigma = 1.; // default: 1 * r/2
double       edge_radius_set = 5.;
double       edge_radius = 5.;
double       adaptive_threashold = 0.;
double       zero_replace_value = 0.;
double       zero_replace_mode =  0;
class MemEdgeKrn *edge_kernel=NULL;
class MemAdaptiveTestKrn *ada_kernel=NULL;


// init-Function
static void edge_init(void)
{
  PI_DEBUG (DBG_L2, "edge Plugin Init");

// This is action remote stuff, stolen from the peak finder PI.
  remote_action_cb *ra = new remote_action_cb ("MATH_FILTER2D_Edge", &edge_non_interactive);
  gapp->RemoteActionList = g_slist_prepend ( gapp->RemoteActionList, ra );
  PI_DEBUG (DBG_L2, "edge-plugin: Adding new Remote Cmd: MATH_FILTER2D_Edge");

  // remote action stuff
}

static void edge_non_interactive( GtkWidget *widget , gpointer pc )
{
  PI_DEBUG (DBG_L2, "edge-plugin: edge is called from script.");

//  cout << "pc: " << ((gchar**)pc)[1] << endl;
//  cout << "pc: " << ((gchar**)pc)[2] << endl;
//  cout << "pc: " << atof(((gchar**)pc)[2]) << endl;

  main_get_gapp()->xsm->MathOperation(&edge_run);
  return;

}

// about-Function
static void edge_about(void)
{
  const gchar *authors[] = { edge_pi.authors, NULL};
  gtk_show_about_dialog (NULL,
			 "program-name",  edge_pi.name,
			 "version", VERSION,
			 "license", GTK_LICENSE_GPL_3_0,
			 "comments", about_text,
			 "authors", authors,
			 NULL
			 );
}

// configure-Function
static void edge_configure(void)
{
  if(edge_pi.app)
    edge_pi.app->message("edge Plugin Configuration");
}

// cleanup-Function
static void edge_cleanup(void)
{
	PI_DEBUG (DBG_L2, "edge Plugin Cleanup");
}

/*
 * special kernels for MemDigiFilter
 * Gausian Edge Kernel
 */

class MemEdgeKrn : public MemDigiFilter{
public:
	MemEdgeKrn (double xms, double xns, int m, int n, MemDigiFilter *adaptive_kernel=NULL, double adaptive_threashold=0., double Sigma=0.0):MemDigiFilter (xms, xns, m, n, adaptive_kernel, adaptive_threashold){ sigma=Sigma; };
	virtual gboolean CalcKernel (){
		int i,j;
		int q=GetLayer ();
		double sig2=(xms-q)*(xns-q)/4.; // set sigmal to "r/2"
                double sig1=sig2;
                double norm=0.0;
                int    mm=0;
                if (sigma!=0.0)
                        sig1=sig2*sigma*sigma;
                if (xms-q <= 1 || xns-q <= 1 || sig2 < 0.5){
                        g_message ("Calculating Edge (Laplace of Gauss) Kernel sigma=0 (delta kern)");
                        data->Z (1.0, n, m);
                        return 0;
                }
		g_message ("Calculating Edge (Laplace of Gauss) Kernel sigma=%g",sqrt(sig2));
		for (i= -m+q; i<=m-q; i++)
                        for (j = -n+q; j<=n-q; j++){
                                double r2 = j*j+i*i;
                                data->Z ((1.-r2/(2.*sig1))/(M_PI*sig1*sig1) * exp (-r2/(2*sig2)), j+n, i+m);
                                norm += r2;
                                mm++;
                        }
                norm /= mm;
		g_message ("Norm=%g [%d]",norm, mm);

                data->mabs_norm (1.);

		return 0;
	};
private:
        double sigma;
};

class MemGaussKrn : public MemDigiFilter{
public:
	MemGaussKrn (double xms, double xns, int m, int n):MemDigiFilter (xms, xns, m, n){};
	virtual gboolean CalcKernel (){
		int i,j;
		int q=GetLayer ();
		double m2 = (xms-q);
		double n2 = (xns-q);
		m2 *= m2; n2 *= n2;
		g_message ("Calculating Gauss Kernel");
		for (i= -m+q; i<=m-q; i++)
			for (j = -n+q; j<=n-q; j++)
				data->Z (4*exp (-(i*i)/m2 -(j*j)/n2), j+n, i+m); 
		return 0;
	};
};

class MemAdaptiveTestKrn : public MemDigiFilter{
public:
	MemAdaptiveTestKrn (double xms, double xns, int m, int n):MemDigiFilter (xms, xns, m, n, NULL, 1.){};
	virtual gboolean CalcKernel (){
		int i,j;
		int q=GetLayer ();
		double m2 = (xms-q);
		double n2 = (xns-q);
		m2 *= m2; n2 *= n2;
                double rmn2 = m2+n2;
                if (xms-q-1 < 1 && xns-q-1 < 1){
                        data->Z (1., n, m);
                        return 0;
                }
		double m2t = (xms-q-1);
		double n2t = (xns-q-1);
		m2t *= m2t; n2t *= n2t;
                double rt2 = m2t+n2t;
		g_message ("Calculating Adaptive Test Kernel");
		for (i= -m+q; i<=m-q; i++)
			for (j = -n+q; j<=n-q; j++){
                                int r2 = i*i + j*j;
                                data->Z (4*exp (-(r2-rt2)/rmn2), j+n, i+m);
                        }
		return 0;
	};
};

static void
on_dialog_response (GtkDialog *dialog,
		    int        response,
		    gpointer   user_data)
{
        *((int *) user_data) = response;
        gtk_window_destroy (GTK_WINDOW (dialog));
}

void setup_multidimensional_data_copy (const gchar *title, Scan *src, int &ti, int &tf, int &vi, int &vf, int *crop_window_xy=NULL, gboolean crop=FALSE){
	UnitObj *Pixel = new UnitObj("Pix","Pix");
	UnitObj *Unity = new UnitObj(" "," ");
	GtkWidget *dialog = gtk_dialog_new_with_buttons (N_(title),
							 gapp->get_main_window  (), // main window
							 (GtkDialogFlags)(GTK_DIALOG_MODAL | GTK_DIALOG_DESTROY_WITH_PARENT),
							 _("_OK"), GTK_RESPONSE_ACCEPT,
							 NULL); 
	BuildParam bp;
        gtk_box_append (GTK_BOX (gtk_dialog_get_content_area (GTK_DIALOG (dialog))), bp.grid);

        bp.grid_add_label ("New Time and Layer bounds:"); bp.new_line ();

	gint t_max = src->number_of_time_elements ()-1;
	if (t_max < 0) t_max=0;

        bp.grid_add_ec ("t-inintial",  Unity, &ti, 0, t_max, ".0f"); bp.new_line ();
        bp.grid_add_ec ("t-final",     Unity, &tf, 0, t_max, ".0f"); bp.new_line ();
#if 0
	if (tnadd){
		bp.grid_add_ec ("t-#add",  Unity, tnadd, 1, t_max, ".0f"); bp.new_line ();
	}
#endif
        bp.grid_add_ec ("lv-inintial", Unity, &vi, 0, src->mem2d->GetNv (), ".0f"); bp.new_line ();
        bp.grid_add_ec ("lv-final",    Unity, &vf, 0, src->mem2d->GetNv (), ".0f"); bp.new_line ();

#if 0
	if (vnadd){
		bp.grid_add_ec ("lv-#add",  Unity, vnadd, 1, src->mem2d->GetNv (), ".0f"); bp.new_line ();
	}
#endif

	if (crop && crop_window_xy){
                bp.grid_add_label ("Crop window bounds:"); bp.new_line ();
                bp.grid_add_ec ("X-left",  Pixel, &crop_window_xy[0], 0, src->mem2d->GetNx ()-1, ".0f"); bp.new_line ();
                bp.grid_add_ec ("Y-top",   Pixel, &crop_window_xy[1], 0, src->mem2d->GetNx ()-1, ".0f"); bp.new_line ();
                bp.grid_add_ec ("X-right", Pixel, &crop_window_xy[2], 0, src->mem2d->GetNx ()-1, ".0f"); bp.new_line ();
                bp.grid_add_ec ("Y-bottom",Pixel, &crop_window_xy[3], 0, src->mem2d->GetNx ()-1, ".0f"); bp.new_line ();
	}

        gtk_widget_show (dialog);
        gtk_dialog_set_default_response (GTK_DIALOG (dialog), GTK_RESPONSE_OK);
        
        int response = GTK_RESPONSE_NONE;
        g_signal_connect (dialog, "response", G_CALLBACK (on_dialog_response), &response);
        
        // wait here on response
        while (response == GTK_RESPONSE_NONE)
                while(g_main_context_pending (NULL)) g_main_context_iteration (NULL, FALSE);
        
	delete Pixel;
	delete Unity;	
}

#if 0
// run-Function -- old
static gboolean edge_run___for_all_vt(Scan *Src, Scan *Dest)
{
	double r = 5.;    // Get Radius
	main_get_gapp()->ValueRequest("2D Convol. Filter Size", "Radius", "Edge kernel size: s = 1+radius  LoG detect sigma=r/2",
			   main_get_gapp()->xsm->Unity, 0., Src->mem2d->GetNx()/10., ".0f", &r);

	int    s = 1+(int)(r + .9); // calc. approx Matrix Radius
	MemEdgeKrn krn(r,r, s,s); // Setup Kernelobject

	int ti=0; 
	int tf=0;
	int vi=0;
	int vf=0;
	gboolean multidim = FALSE;
	
	if (Src->data.s.ntimes != 1 || Src->mem2d->GetNv () != 1){
		multidim = TRUE;
		do {
			ti=vi=0;
			tf=Src->number_of_time_elements ()-1;
			if (tf < 0) tf = 0;
			vf=Src->mem2d->GetNv ()-1;
			setup_multidimensional_data_copy ("Multidimensional Edge", Src, ti, tf, vi, vf);
		} while (ti > tf || vi > vf);

		main_get_gapp()->progress_info_new ("Multidimenssional Edge", 2);
		main_get_gapp()->progress_info_set_bar_fraction (0., 1);
		main_get_gapp()->progress_info_set_bar_fraction (0., 2);
		main_get_gapp()->progress_info_set_bar_text ("Time", 1);
		main_get_gapp()->progress_info_set_bar_text ("Value", 2);
	}

	int ntimes_tmp = tf-ti+1;
	for (int time_index=ti; time_index <= tf; ++time_index){
		Mem2d *m = Src->mem2d_time_element (time_index);
		if (multidim)
			main_get_gapp()->progress_info_set_bar_fraction ((gdouble)(time_index-ti)/(gdouble)ntimes_tmp, 1);

                // testing
                m->data->replace (0., zero_replace_value);
                
		Dest->mem2d->Resize (m->GetNx (), m->GetNy (), vf-vi+1, m->GetTyp());
		for (int v_index = vi; v_index <= vf; ++v_index){
			m->SetLayer (v_index);
			Dest->mem2d->SetLayer (v_index-vi);

			krn.Convolve(m, Dest->mem2d); // Do calculation of Kernel and then do convolution

		}
		Dest->append_current_to_time_elements (time_index-ti, m->get_frame_time ());
	}

	Dest->data.s.ntimes = ntimes_tmp;
	Dest->data.s.nvalues=Dest->mem2d->GetNv ();

	if (multidim){
		main_get_gapp()->progress_info_close ();
		Dest->retrieve_time_element (0);
		Dest->mem2d->SetLayer(0);
	}


	return MATH_OK;
}
#endif



// run-Function -- may gets called for all layers and time if multi dim scan data is present!
static gboolean edge_run(Scan *Src, Scan *Dest)
{
  //	edge_run_radius(Src, Dest);
  //	return MATH_OK;

// check for multi dim calls, make sure not to ask user for paramters for every layer or time step!
        static gboolean ask_configure = true;
        static double ask_again = 1.0;

        double gr;
        GSettings *global_settings = g_settings_new (GXSM_RES_BASE_PATH_DOT ".global");
        // looup radius in settings
        gr = g_settings_get_double (global_settings, "math-global-share-variable-radius");
        g_message ("math-global-share-variable-radius: %g", gr);
        g_settings_set_double (global_settings, "math-global-share-variable-radius", -1.0); // invalide for next time
        g_clear_object (&global_settings);
        if (gr >= 0.0){ // valid, use it and no more questions
                edge_radius = gr;
        } else {
                ask_again = ask_configure ? 1.0 : 0.0; 
                if ((Src->mem2d->get_t_index () == 0 && Src->mem2d->GetLayer () == 0) || !edge_kernel || !ada_kernel || ask_configure) {

                        edge_radius_set = edge_radius;
                        g_message("edge_run for ti=%d, vi=%d", Src->mem2d->get_t_index (), Src->mem2d->GetLayer ());

                        const gchar* config_label[7] = { "Radius", "Adaptive Threashold", "Background f0", "Zero Replace Mode", "Krn Sigma", "Ask Again", NULL };
                        const gchar* config_info[6]  = { "Edge Kernel Radius. Convol Matrix[2R+2, 2R+1]", "Adaptive Threashold Value", "Replace Background (0) by f0", "Zero Replace none: 0, by value:1, auto:2", "Kernel Sigma x r/2", "Ask for filter setup again" };
                        UnitObj *config_units[6] { gapp->xsm->Unity,  gapp->xsm->data.Zunit, gapp->xsm->data.Zunit, gapp->xsm->Unity, gapp->xsm->Unity, gapp->xsm->Unity};
                        double config_minv[6] = { -1., -1e10, -1e10, 0., -10., -1};
                        double config_maxv[6] = { Src->mem2d->GetNx()/10., 1e10, 1e10, 10., 10., 1 };
                        const gchar* config_fmt[6]  = { ".0f", "g", "g", "g", "g", ".0f" };
                        double *config_values[6] = { &edge_radius_set, &adaptive_threashold, &zero_replace_value, &zero_replace_mode, &krn_sigma, &ask_again };    // Radius, Adaptive Threashold, Mode

                        gapp->ValueRequestList ("Edge Filter Configuration",
                                                config_label, config_info, config_units,
                                                config_minv, config_maxv, config_fmt,
                                                config_values
                                                );

                        ask_configure = ask_again != 0.0 ? true : false; 
                }
                edge_radius = edge_radius_set;
        }        
        if (edge_kernel)
                free (edge_kernel);

        if (ada_kernel)
                free (ada_kernel);

        g_clear_object (&global_settings);
                
        g_message ("Setup MemAdaptiveTestKrn");
        int    s = 1+(int)(edge_radius + .9); // calc. approx Matrix Radius
        ada_kernel = new MemAdaptiveTestKrn (edge_radius,edge_radius, s,s); // calc. convol adaptive test kernel
        ada_kernel->set_kname ("gxsm_edge_ada_kernel");
        ada_kernel->InitializeKernel ();

        g_message ("Setup MemAdaptiveCoreKrn");
        edge_kernel = new MemEdgeKrn (edge_radius,edge_radius, s,s, ada_kernel, adaptive_threashold/Src->data.s.dz, krn_sigma); // calc. convol kernel
        edge_kernel->set_kname ("gxsm_edge_edge_log_kernel");
        edge_kernel->InitializeKernel ();
 
        g_message ("Setup Kernel Completed, Executing Convolve");

        if (!Src || !Dest)
                return 0;

        if (zero_replace_mode > 1.5)
                Src->mem2d->data->replace (0., -2e8, 0.01);
        if (zero_replace_mode > 0.5)
                Src->mem2d->data->replace (0., zero_replace_value/Src->data.s.dz, 0.01);

	MOUSERECT msr;
	MkMausSelect (Src, &msr, Src->mem2d->GetNx(), Src->mem2d->GetNy());
	if( msr.xSize  > edge_radius && msr.ySize >  edge_radius && msr.xSize  < Src->mem2d->GetNx() && msr.ySize < Src->mem2d->GetNy() && gapp->xsm->MausMode() == MRECTANGLE){
                Dest->data.copy (Src->data);

                Dest->mem2d->Resize (msr.xSize, msr.ySize);
                Dest->data.s.nx = msr.xSize;
                Dest->data.s.ny = msr.ySize;
                Dest->data.s.x0 += (msr.xLeft + msr.xSize/2 - Src->data.s.nx/2)*Src->data.s.dx;
                if (Src->data.orgmode == SCAN_ORG_CENTER)
                        Dest->data.s.y0 -= (msr.yTop + msr.ySize/2 - Src->data.s.ny/2)*Src->data.s.dy;
                else
                        Dest->data.s.y0 -= msr.yTop*Src->data.s.dy;

                // Adapt to next possible value  
                Dest->data.s.rx = Dest->mem2d->GetNx () * Dest->data.s.dx;
                Dest->data.s.ry = Dest->mem2d->GetNy () * Dest->data.s.dy;
    

                g_message ("CROP: SRC(%d,%d, %d, %d)",
                           Src->data.s.nx, Src->data.s.ny, Src->data.s.nvalues, Src->data.s.ntimes);
                g_message ("CROP: NEW(%d,%d) = from [(%d,%d) : (%d,%d)]",
                           Dest->data.s.nx, Dest->data.s.ny,
                           msr.xLeft, msr.yTop,
                           msr.xRight, msr.yBottom);
        
                Mem2d tmp (Dest->mem2d);
                tmp.CopyFrom (Src->mem2d, msr.xLeft,msr.yTop,
                              0,0, tmp.GetNx (), tmp.GetNy ());
                edge_kernel->Convolve (&tmp, Dest->mem2d); // do convolution
        } else {
                
                edge_kernel->Convolve (Src->mem2d, Dest->mem2d); // do convolution
        }

        Dest->mem2d->data->CopyLookups (Src->mem2d->data, msr.xLeft,msr.yTop);
        Dest->mem2d->copy_layer_information (Src->mem2d);
        
	return MATH_OK;
}




static gboolean edge_runXXX(Scan *Src, Scan *Dest)
{
  //	edge_run_radius(Src, Dest);
  //	return MATH_OK;

// check for multi dim calls, make sure not to ask user for paramters for every layer or time step!
        static gboolean ask_configure = true;
        static double ask_again = 1.0;
        ask_again = ask_configure ? 1.0 : 0.0; 
	if ((Src->mem2d->get_t_index () == 0 && Src->mem2d->GetLayer () == 0) || !edge_kernel || !ada_kernel || ask_configure) {

                g_message("edge_run for ti=%d, vi=%d", Src->mem2d->get_t_index (), Src->mem2d->GetLayer ());

                const gchar* config_label[7] = { "Radius", "Adaptive Threashold", "Background f0", "Zero Replace Mode", "Krn Sigma", "Ask Again", NULL };
                const gchar* config_info[6]  = { "Edge Kernel Radius. Convol Matrix[2R+2, 2R+1]", "Adaptive Threashold Value", "Replace Background (0) by f0", "Zero Replace none: 0, by value:1, auto:2", "Kernel Sigma x r/2", "Ask for filter setup again" };
                UnitObj *config_units[6] { gapp->xsm->Unity,  gapp->xsm->data.Zunit, gapp->xsm->data.Zunit, gapp->xsm->Unity, gapp->xsm->Unity, gapp->xsm->Unity};
                double config_minv[6] = { 0., -1e10, -1e10, 0., -10., -1};
                double config_maxv[6] = { Src->mem2d->GetNx()/10., 1e10, 1e10, 10., 10., 1 };
                const gchar* config_fmt[6]  = { ".0f", "g", "g", "g", "g", ".0f" };
                double *config_values[6] = { &edge_radius, &adaptive_threashold, &zero_replace_value, &zero_replace_mode, &krn_sigma, &ask_again };    // Radius, Adaptive Threashold, Mode

                gapp->ValueRequestList ("Edge Filter Configuration",
                                        config_label, config_info, config_units,
                                        config_minv, config_maxv, config_fmt,
                                        config_values
                                        );

                ask_configure = ask_again != 0.0 ? true : false; 

		if (edge_kernel)
			free (edge_kernel);

		if (ada_kernel)
			free (ada_kernel);
                
                g_message ("Setup MemAdaptiveTestKrn");
		int    s = 1+(int)(edge_radius + .9); // calc. approx Matrix Radius
		ada_kernel = new MemAdaptiveTestKrn (edge_radius,edge_radius, s,s); // calc. convol adaptive test kernel
                ada_kernel->set_kname ("gxsm_edge_ada_kernel");
                ada_kernel->InitializeKernel ();

                g_message ("Setup MemAdaptiveCoreKrn");
	edge_kernel = new MemEdgeKrn (edge_radius,edge_radius, s,s, ada_kernel, adaptive_threashold/Src->data.s.dz, krn_sigma); // calc. convol kernel
                edge_kernel->set_kname ("gxsm_edge_edge_log_kernel");
                edge_kernel->InitializeKernel ();
 
                g_message ("Setup Kernel Completed, Executing Convolve");

		if (!Src || !Dest)
			return 0;
	}	

        if (zero_replace_mode > 1.5)
                Src->mem2d->data->replace (0., -2e8, 0.01);
        if (zero_replace_mode > 0.5)
                Src->mem2d->data->replace (0., zero_replace_value/Src->data.s.dz, 0.01);

	MOUSERECT msr;
	MkMausSelect (Src, &msr, Src->mem2d->GetNx(), Src->mem2d->GetNy());
	if( msr.xSize  > 2 && msr.ySize > 2 && gapp->xsm->MausMode() == MRECTANGLE){
                Dest->data.copy (Src->data);

                Dest->mem2d->Resize (msr.xSize, msr.ySize);
                Dest->data.s.nx = msr.xSize;
                Dest->data.s.ny = msr.ySize;
                Dest->data.s.x0 += (msr.xLeft + msr.xSize/2 - Src->data.s.nx/2)*Src->data.s.dx;
                if (Src->data.orgmode == SCAN_ORG_CENTER)
                        Dest->data.s.y0 -= (msr.yTop + msr.ySize/2 - Src->data.s.ny/2)*Src->data.s.dy;
                else
                        Dest->data.s.y0 -= msr.yTop*Src->data.s.dy;

                // Adapt to next possible value  
                Dest->data.s.rx = Dest->mem2d->GetNx () * Dest->data.s.dx;
                Dest->data.s.ry = Dest->mem2d->GetNy () * Dest->data.s.dy;
    

                g_message ("CROP: SRC(%d,%d, %d, %d)",
                           Src->data.s.nx, Src->data.s.ny, Src->data.s.nvalues, Src->data.s.ntimes);
                g_message ("CROP: NEW(%d,%d) = from [(%d,%d) : (%d,%d)]",
                           Dest->data.s.nx, Dest->data.s.ny,
                           msr.xLeft, msr.yTop,
                           msr.xRight, msr.yBottom);
        
                Mem2d tmp (Dest->mem2d);
                tmp.CopyFrom (Src->mem2d, msr.xLeft,msr.yTop,
                              0,0, tmp.GetNx (), tmp.GetNy ());
                edge_kernel->Convolve (&tmp, Dest->mem2d); // do convolution
        } else {
                
                edge_kernel->Convolve (Src->mem2d, Dest->mem2d); // do convolution
        }
	return MATH_OK;
}


#if 0

// run-Function -- may gets called for all layers and time if multi dim scan data is present!
static gboolean edge_run(Scan *Src, Scan *Dest)
{
  //	edge_run_radius(Src, Dest);
  //	return MATH_OK;

// check for multi dim calls, make sure not to ask user for paramters for every layer or time step!
	if ((Src->mem2d->get_t_index () == 0 && Src->mem2d->GetLayer () == 0) || !edge_kernel || !ada_kernel) {

                g_message("edge_run for ti=%d, vi=%d", Src->mem2d->get_t_index (), Src->mem2d->GetLayer ());

                const gchar* config_label[6] = { "Radius", "Adaptive Threashold", "Background f0", "Zero Replace Mode", "Krn Sigma", NULL };
                const gchar* config_info[5]  = { "Edge Kernel Radius. Convol Matrix[2R+2, 2R+1]", "Adaptive Threashold Value", "Replace Background (0) by f0", "Zero Replace none: 0, by value:1, auto:2", "Kernel Sigma x r/2" };
                UnitObj *config_units[5] { main_get_gapp()->xsm->Unity,  main_get_gapp()->xsm->data.Zunit, main_get_gapp()->xsm->data.Zunit, main_get_gapp()->xsm->Unity, main_get_gapp()->xsm->Unity,};
                double config_minv[5] = { 0., -1e10, -1e10, 0., -10.};
                double config_maxv[5] = { Src->mem2d->GetNx()/10., 1e10, 1e10, 10., 10. };
                const gchar* config_fmt[5]  = { ".0f", "g", "g", "g", "g" };
                double *config_values[5] = { &edge_radius, &adaptive_threashold, &zero_replace_value, &zero_replace_mode, &krn_sigma };    // Radius, Adaptive Threashold, Mode

                main_get_gapp()->ValueRequestList ("Edge Filter Configuration",
                                        config_label, config_info, config_units,
                                        config_minv, config_maxv, config_fmt,
                                        config_values
                                        );
		if (edge_kernel)
			free (edge_kernel);

		if (ada_kernel)
			free (ada_kernel);
                
                g_message ("Setup MemAdaptiveTestKrn");
		int    s = 1+(int)(edge_radius + .9); // calc. approx Matrix Radius
		ada_kernel = new MemAdaptiveTestKrn (edge_radius,edge_radius, s,s); // calc. convol adaptive test kernel
                ada_kernel->set_kname ("gxsm_edge_ada_kernel");
                ada_kernel->InitializeKernel ();

                g_message ("Setup MemAdaptiveCoreKrn");
		edge_kernel = new MemEdgeKrn (edge_radius,edge_radius, s,s, ada_kernel, adaptive_threashold/Src->data.s.dz, krn_sigma); // calc. convol kernel
                edge_kernel->set_kname ("gxsm_edge_edge_log_kernel");
                edge_kernel->InitializeKernel ();
 
                g_message ("Setup Kernel Completed, Executing Convolve");

		if (!Src || !Dest)
			return 0;
	}	

        if (zero_replace_mode > 1.5)
                Src->mem2d->data->replace (0., -2e8, 0.01);
        if (zero_replace_mode > 0.5)
                Src->mem2d->data->replace (0., zero_replace_value/Src->data.s.dz, 0.01);
                
	edge_kernel->Convolve (Src->mem2d, Dest->mem2d); // do convolution

	return MATH_OK;
}

#endif

static gboolean edge_run_radius(Scan *Src, Scan *Dest)
{
	// equals edge-run except ValueRequest
	double r = 5.0;    // Get Radius
	main_get_gapp()->ValueRequest("2D Convol. Filter Setup", "Radius", "Edge kernel size: s = 1+radius  LoG detect sigma=r/2",
			   main_get_gapp()->xsm->Unity, 0., Src->mem2d->GetNx()/10., ".0f", &r);

	double r_adaptive_min = r;    // Get Radius
	main_get_gapp()->ValueRequest("2D Convol. Filter Setup", "Radius Adaptive Min", "Edge kernel size: s = 1+radius  LoG detect sigma=r/2",
			   main_get_gapp()->xsm->Unity, 0., Src->mem2d->GetNx()/10., ".0f", &r_adaptive_min);

	double adaptive_threashold = 0.1;    // Get Radius
	main_get_gapp()->ValueRequest("2D Convol. Filter Setup", "Threashold", "adaptive threashold",
			   main_get_gapp()->xsm->Unity, 0., Src->mem2d->GetNx()/10., ".0f", &adaptive_threashold);

        if (zero_replace_value > 0.)
                Src->mem2d->data->replace (0., zero_replace_value, 0.01);

        
	int    s = 1+(int)(r + .9); // calc. approx Matrix Radius
	MemEdgeKrn krn (r,r, s,s); // Setup Kernelobject
	krn.Convolve (Src->mem2d, Dest->mem2d); // Do calculation of Kernel and then do convolution

	if (adaptive_threashold > 0.){
		adaptive_threashold /= Src->data.s.dz;
#if 0
		int    sa = 1+(int)(r_adaptive_min + .9); // calc. approx Matrix Radius
		MemEdgeKrn krn_a (r_adaptive_min,r_adaptive_min, sa,sa); // Setup Kernelobject
		Mem2d ma (Dest->mem2d);
		krn_a.Convolve (Src->mem2d, &ma); // Do calculation of Kernel and then do convolution
#endif
		Mem2d mg (Dest->mem2d);
		MemGaussKrn gauss_kernel(r,r, s,s); // calc. convol kernel
		gauss_kernel.Convolve(Src->mem2d, &mg); // Do calculation of Kernel and then do convolution

		for(int v=0; v<Dest->mem2d->GetNv () && v<Src->mem2d->GetNv (); ++v)
			for(int line=0; line<Dest->mem2d->GetNy (); ++line)
				for(int col=0; col<Dest->mem2d->GetNx (); ++col)
					if (fabs (Src->mem2d->GetDataPkt (col, line, v) - mg.GetDataPkt (col, line, v)) < adaptive_threashold){
						g_message ("adad=%g",Src->mem2d->GetDataPkt (col, line, v) - mg.GetDataPkt (col, line, v));
						Dest->mem2d->PutDataPkt (mg.GetDataPkt (col, line, v), col, line, v);
					}
	}
	
	return MATH_OK;
}

