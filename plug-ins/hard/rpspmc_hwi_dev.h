/* -*- Mode: C++; indent-tabs-mode: nil; c-basic-offset: 8 c-style: "K&R" -*- */

/* Gnome gxsm - Gnome X Scanning Microscopy
 * universal STM/AFM/SARLS/SPALEED/... controlling and
 * data analysis software
 *
 * Gxsm Plugin Name: spm_scancontrol.h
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

#ifndef __RPSPMC_HWI_DEV_H
#define __RPSPMC_HWI_DEV_H

#include <config.h>
#include "plugin.h"

#include "unit.h"
#include "pcs.h"
#include "xsmtypes.h"
#include "glbvars.h"
#include "action_id.h"

#include "core-source/app_profile.h"
#include "rpspmc_hwi_structs.h"

#include "json_talk.h"
#include "rpspmc_stream.h"

#include "rpspmc_conversions.h"

// forward defs
//extern PACPLL_parameters pacpll_parameters;
//extern PACPLL_signals pacpll_signals;
//extern SPMC_parameters spmc_parameters;
//extern JSON_parameter PACPLL_JSON_parameters[];
//extern JSON_signal PACPLL_JSON_signals[];


/*
 * RPSPMC hardware interface class -- derived from GXSM XSM_hardware abstraction class
 * =======================================================================
 */

extern void rpspmc_gvp_preview_redraw (); // rpspmc_control.cpp, request GVP preview redraw, thread safe

class rpspmc_hwi_dev : public XSM_Hardware, public RP_stream{

public: 
	friend class RPSPMC_Control;

	rpspmc_hwi_dev();
	virtual ~rpspmc_hwi_dev();

	virtual void hwi_init_overrides();
        
        void update_hardware_mapping_to_rpspmc_source_signals ();
        
        static void spmc_stream_connect_cb (GtkWidget *widget, rpspmc_hwi_dev *self);
        virtual const gchar *get_rp_address ();

        static gboolean update_status_idle(gpointer self);
        virtual void status_append (const gchar *msg, bool schedule_from_thread=false);
        virtual void on_connect_actions();
        virtual int on_new_data (gconstpointer contents, gsize len, bool init=false);
        //virtual int on_new_Z85Vector_message (double *dvector, gsize len); // called RP_stream class on vector message

	/* Parameter  */
	virtual long GetMaxLines(){ return 32000; };
        
	virtual const gchar* get_info() { return info_blob ? info_blob : "RPSPMC 4 GXSM ** not connected: Check Restart or Re-Connect in SPM Control Window, Tab: RedPitaya Web Socket to establish connection."; };
        void info_append (const gchar *s) { if (s) { gchar *ns = g_strdup_printf ("%s%s", info_blob?info_blob:" ", s); g_free (info_blob); info_blob = ns; } else  { g_free (info_blob); info_blob = NULL; }};
        gchar *info_blob;

	/* Hardware realtime monitoring -- all optional */
	/* default properties are
	 * "X" -> current realtime tip position in X, inclusive rotation and offset
	 * "Y" -> current realtime tip position in Y, inclusive rotation and offset
	 * "Z" -> current realtime tip position in Z
	 * "xy" -> X and Y
	 * "zxy" -> Z, X, Y  in Volts!
         * "O" -> Offset -> z0, x0, y0 (Volts)
         * "f0I" -> 
	 * "U" -> current bias
         * "W" -> WatchDog
	 */
	virtual gint RTQuery () { return RPSPMC_data_y_index; }; // actual progress on scan -- y-index mirror from FIFO read
	virtual gint RTQuery (const gchar *property, double &val1, double &val2, double &val3);
	virtual gint RTQuery (const gchar *property, int n, gfloat *data);
	virtual gint RTQuery (const gchar *property, int n, double *data);
        
	/* high level calls for instrument condition checks -- TODO */
	virtual gint RTQuery_clear_to_start_scan (){ return 1; };
	virtual gint RTQuery_clear_to_start_probe (){ return 1; };
	virtual gint RTQuery_clear_to_move_tip (){ return 1; };

	int is_scanning() { return ScanningFlg; };

	virtual double GetUserParam (gint n, gchar *id=NULL) { return 0.; };
	virtual gint   SetUserParam (gint n, gchar *id=NULL, double value=0.) { return 0; };
	
	virtual double GetScanrate () { return 1.; }; // query current set scan rate in s/pixel

	virtual int RotateStepwise(int exec=1); // rotation not implemented in simulation, if required set/update scan angle here

	virtual gboolean SetOffset(double x, double y); // set offset to coordinated (non rotated)

        virtual gboolean MovetoXY (double x, double y); // set tip position in scan coordinate system (potentially rotated)

        gboolean CenterZOffset();
        gboolean ZOffsetMove(double dv=0.);
        
	void delayed_tip_move_update ();
	static guint delayed_tip_move_update_callback (rpspmc_hwi_dev *dspc);
        gint delayed_tip_move_update_timer_id;
        double requested_tip_move_xy[2];
        
	virtual void StartScan2D() { PauseFlg=0; ScanningFlg=1; KillFlg=FALSE; };
        // EndScan2D() is been called until it returns TRUE from scan control idle task until it returns FALSE (indicating it's completed)
	virtual gboolean EndScan2D() { ScanningFlg=0; GVP_abort_vector_program (); rpspmc_gvp_preview_redraw (); return FALSE; };
	virtual void PauseScan2D()   { PauseFlg=1; };
	virtual void ResumeScan2D()  { PauseFlg=0; };
	virtual void KillScan2D()    { PauseFlg=0; KillFlg=TRUE; };

        // ScanLineM():
        // Scan setup: (yindex=-2),
        // Scan init: (first call with yindex >= 0)
        // while scanning following calls are progress checks (return FALSE when yindex line data transfer is completed to go to next line for checking, else return TRUE to continue with this index!
	virtual gboolean ScanLineM(int yindex, int xdir, int muxmode, //srcs_mask, // muxmode
				   Mem2d *Mob[MAX_SRCS_CHANNELS],
				   int ixy_sub[4]);

        int start_data_read (int y_start, 
                             int num_srcs0, int num_srcs1, int num_srcs2, int num_srcs3, 
                             Mem2d **Mob0, Mem2d **Mob1, Mem2d **Mob2, Mem2d **Mob3);

	virtual int ReadProbeData (int dspdev=0, int control=0);

        inline void skip_to_next_header ();
        int GVP_expect_header(double *pv, int &index_all);
        int GVP_expect_point(double *pv, int &index_all);

        
	int probe_fifo_thread_active;
	int fifo_data_y_index;

	int fifo_data_num_srcs[4]; // 0: XP, 1: XM, 2: 2ND_XP, 3: 2ND_XM
	Mem2d **fifo_data_Mobp[4]; // 0: XP, 1: XM, 2: 2ND_XP, 3: 2ND_XM


        
        // dummy template signal management
	// SIGNAL MANAGEMENT

        void set_spmc_signal_mux (int source[6]);

        int read_GVP_data_block_to_position_vector (int offset, gboolean expect_full_header=false);
       
        int subscan_data_y_index_offset;

   	Mem2d **Mob_dir[4]; // reference to scan memory object (mem2d)
	long srcs_dir[4]; // souce channel coding
	int nsrcs_dir[4]; // number of source channes active
        gint ScanningFlg;
        gint PauseFlg;

protected:
	int thread_sim; // connection to SRanger used by thread

private:
	GThread *data_read_thread;
	GThread *probe_data_read_thread;
        gboolean KillFlg;

        GMutex RTQmutex;

        gint32 GVP_stream_buffer[EXPAND_MULTIPLES*DMA_SIZE];
        GMutex GVP_stream_buffer_mutex;
        int GVP_stream_buffer_offset;
        int GVP_stream_buffer_AB;
        int GVP_stream_buffer_position;
        int GVP_stream_status;

        double z_offset_internal;
        
public:
        gint last_vector_index;

        // system history buffer FIFO
        // written by stream thread (push_history_vector), read by main thread -- access only with history_mutex locked
        // CHANGE 2026-12-28 (PZ/Claude): ring buffer instead of a GSList. The list removed its oldest entry with
        // g_slist_last + g_slist_delete_link, two walks over 32769 nodes per push (20 pushes per readings message).
        // Once the history was full the stream thread ran at 100% CPU, the websocket backed up (MBs unread) and the
        // RP stream server held back GVP data: slow or "hanging" GVP runs. Now O(1) per push, same capacity and order.
        double *rpspmc_history;   // ring: hist_cap blocks of history_block_size doubles
        guint  history_len;       // valid blocks, <= hist_cap
        int    history_block_size;
        guint  hist_cap  = 2*16384+1;
        guint  hist_head = 0;     // next block to write
        GMutex history_mutex;
        // pointer to the i-th newest block (0: newest), i < history_len; history_mutex must be locked
        double* history_block (guint i){
                return &rpspmc_history[(size_t)((hist_head + hist_cap - 1 - i) % hist_cap) * history_block_size];
        };
        void push_history_vector (void *shm_mirror_block, int min_size){
                g_mutex_lock (&history_mutex);
                if (!rpspmc_history || min_size != history_block_size){ // first use or new block size: (re)allocate, start empty
                        delete[] rpspmc_history;
                        rpspmc_history = new double [(size_t)hist_cap * min_size];
                        history_block_size = min_size;
                        hist_head = 0;
                        history_len = 0;
                }
                memcpy (&rpspmc_history[(size_t)hist_head * history_block_size], shm_mirror_block, min_size * sizeof(double));
                hist_head = (hist_head + 1) % hist_cap;
                if (history_len < hist_cap)
                        ++history_len;
                g_mutex_unlock (&history_mutex);

                // RPSPMC HISTORY BLOCK:
                // [0..9]:    RPSPMC  Meter Monitors: XYZ MAX MIN (3x3), gint64: NOW TIME as of g_get_real_time ()   X012, Y345, Z678, T9   ** time in number of microseconds since January 1, 1970 UTC.
                // [10,..31]: RPSPMC  Monitors: Bias, reg, set,   GPVU,A,B,AM,FM, MUX, Signal (Current), AD463x[2], XYZ, XYZ0, XYZS
                // [40,..47]: PAC-PLL Monitors: dc-offset, exec_ampl_mon, dds_freq_mon, volume_mon, phase_mon, control_dfreq_mon
                
        };
        
        guint get_history_len (){
                g_mutex_lock (&history_mutex);
                guint len = history_len;
                g_mutex_unlock (&history_mutex);
                return len;
        };
        
        void get_history_vector (int pos, double *histarr, int n){ // newest first, up to min(n, history_len) values
                double *arr = histarr;
                g_mutex_lock (&history_mutex);
                if (pos >= 0 && pos < history_block_size && rpspmc_history)
                        for (guint i=0; i<history_len && (int)i<n; ++i)
                                *arr++ = history_block (i)[pos];
                g_mutex_unlock (&history_mutex);
        };
        void get_history_vector_f (int pos, gfloat *histarr, int n){
                gfloat *arr = histarr;
                int i=0;
                static int k=0;
                g_mutex_lock (&history_mutex);
                if (pos < 0 || pos >= history_block_size){
                        g_mutex_unlock (&history_mutex);
                        return;
                }
                if (rpspmc_history && history_len > 0){
                        for (guint j=0; j<history_len && (int)j<n; ++j)
                                *arr++ = (gfloat) history_block (j)[pos];
                        g_mutex_unlock (&history_mutex);
                } else{
                        g_mutex_unlock (&history_mutex);
                        k++;
                        for (i=0; i<n; i++)
                                *arr++ = (gfloat) sin((i+k)*2*M_PI*10/n);
                }
        };
        void free_history (){
                g_mutex_lock (&history_mutex);
                delete[] rpspmc_history;
                rpspmc_history = NULL;
                history_len = 0;
                hist_head = 0;
                history_block_size = 0;
                g_mutex_unlock (&history_mutex);
        };
        
        //SPM_emulator *spm_emu; // DSP emulator for dummy data generation and minimal SPM behavior
        void GVP_execute_vector_program(); // non blocking, initializes and starts DMA <-> FPGA,stream server and then initiated GVP execution
	void GVP_abort_vector_program (); // stops GVP and DMA streaming

        void GVP_execute_only_vector_program(); // GVP execute only, no read back (data is been ignored)
        void GVP_reset_vector_program (); // reset GVP only, no DMA abort, etc
        void GVP_reset_vector_components (int mask); // reset GVP components my mask

        void GVP_vp_init ();
        void GVP_start_data_read(); // non blocking

        void GVP_reset_UAB ();

	
        PROBE_HEADER_POSITIONVECTOR GVP_vp_header_current;

	int GVP_read_program_vector(int i, PROBE_VECTOR_GENERIC *v){
		if (i >= MAX_PROGRAM_VECTORS || i < 0)
			return 0;
                // NOTE: READINGN BACK NOT YET USED NOR SUPPORTED BY RPSPMC !!!
		// memcpy (v, &vector_program[i], sizeof (PROBE_VECTOR_GENERIC));
		return -1;
	};
	int GVP_write_program_vector(int i, PROBE_VECTOR_GENERIC *v, PROBE_VECTOR_EXTENSION *vx=NULL);

        gint RPSPMC_GVP_section_count;
        gint RPSPMC_GVP_n;
        
        gint RPSPMC_GVP_secn;
        gint RPSPMC_data_y_count;
        gint RPSPMC_data_z_value;
        gint RPSPMC_data_y_index;
        gint RPSPMC_data_x_index;

        gboolean abort_GVP_flag;
};

#endif
