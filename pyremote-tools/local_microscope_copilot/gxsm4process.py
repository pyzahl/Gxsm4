#!/usr/bin/env python3

### #!/usr/bin/env python

## * Python Gxsm4 RPSPMC interprocess control libraray
## * provides:
## * PySHM + RPSPMC Monitors
## * External Gxsm4 pyremote extension and compatibility wrapper.
## * 
## * Copyright (C) 2026 Percy Zahl
## *
## * Author: Percy Zahl 
## *
## * This program is free software; you can redistribute it and/or modify
## * it under the terms of the GNU General Public License as published by
## * the Free Software Foundation; either version 2 of the License, or
## * (at your option) any later version.
## *
## * This program is distributed in the hope that it will be useful,
## * but WITHOUT ANY WARRANTY; without even the implied warranty of
## * MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
## * GNU General Public License for more details.
## *
## * You should have received a copy of the GNU General Public License
## * along with this program; if not, write to the Free Software
## * Foundation, Inc., 59 Temple Place, Suite 330, Boston, MA 02111-1307, USA.

"""Client of a running gxsm4: remote calls over the PySHM block and the RPSPMC monitor block (shared memory).

gxsm4 owns both blocks: clients map them and never close them. Used by the local microscope copilot and by scripts."""
import types
import faulthandler; faulthandler.enable()

version = "1.0.0"

import time
import fcntl
#from threading import Timer

import struct
import array
import math
import pickle
import copy

import numpy as np

from multiprocessing import shared_memory
from multiprocessing.resource_tracker import unregister

import os
import psutil
import signal

import threading
import asyncio
from contextlib import contextmanager

METH_ERR_CODE = ['OK', 'E:RESULT EXCEEDS SHM SIZE', 'E:PySHM Init Error', 'E:PySHM unsupported method flags', 'E:PySHM invalid method name', 'E:PySHM Unknow Error Code']

PYSHM_GXSM_PROCESS_VERSION = '1.0.1'

class gxsm_process():
        """Connection to one running gxsm4: set / get, scan control, image data and live monitors (parameters: __init__)."""
        # verbose = 0: no messages but startup
        # verbose = 1: basic messages, timing perf info
        # verbose = 2: all messages
        def __init__(self, verbose=0, use_asyncio=False):

                """Attach to a running gxsm4 process (PySHM) and the RPSPMC monitor SHM block.

                Reads timeouts, lock file path and minimum call interval from the
                environment (GXSM_PYSHM_TIMEOUT_S, GXSM_PYSHM_LOCK_FILE,
                GXSM_PYSHM_LOCK_TIMEOUT_S, GXSM_PYSHM_MIN_INTERVAL_S), creates the
                process-local RLock, finds the gxsm4 PID, maps both SHM segments (never
                closes them: gxsm4 owns them) and does one initial ``read_status()``.
                Mapping the PySHM block performs one PySHM call ('help').

                Args:
                    verbose (int, optional): 0 startup messages only, 1 basic messages and timing, 2 all
                        messages. Defaults to 0.
                    use_asyncio (bool, optional): Unused (asyncio lock is disabled). Defaults to False.
                """
                self.verbose  = verbose
                self.pyshm_timeout_s = float(os.environ.get("GXSM_PYSHM_TIMEOUT_S", "90.0"))
                self.pyshm_file_lock_path = os.environ.get(
                        "GXSM_PYSHM_LOCK_FILE",
                        "/tmp/gxsm4_pyshm_transaction.lock",
                )
                self.pyshm_file_lock_timeout_s = float(os.environ.get(
                        "GXSM_PYSHM_LOCK_TIMEOUT_S",
                        str(self.pyshm_timeout_s),
                ))
                self.pyshm_file_lock_fd = None
                self.pyshm_min_interval_s = float(os.environ.get("GXSM_PYSHM_MIN_INTERVAL_S", "0.05"))
                self._last_pyshm_completion_s = 0.0
                #self.Masyncio = use_asyncio
                
                print ('Gxsm4 Process Class Init. PySHM + RPSPMC Monitors. V {}'.format(self.version()))
                print ('External Gxsm4 pyremote extension and compatibility wrapper')
                print ('Verbose Level: {}'.format(self.verbose))
                print ('***********************************************************')
                
                # RPSPMC XYZ Monitors via GXSM4 
                self.XYZ_monitor = {
                        'monitor': [0.0,0.0,0.0], # Volts
                        'monitor_min': [0.0,0.0,0.0],
                        'monitor_max': [0.0,0.0,0.0],
                }
                self.rpspmc = {
                        'bias':    0.0,    # Volts
                        'current': 0.0, # nA
                        'gvp' :    { 'x':0.0, 'y':0.0, 'z': 0.0, 'u': 0.0, 'a': 0.0, 'b': 0.0, 'am':0.0, 'fm':0.0 },
                        'pac' :    { 'dds_freq': 0.0, 'ampl': 0.0, 'exec':0.0, 'phase': 0.0, 'freq': 0.0, 'dfreq': 0.0, 'dfreq_ctrl': 0.0 },
                        'zservo':  { 'mode': 0.0, 'setpoint': 0.0, 'cp': 0.0, 'ci': 0.0, 'cp_db': 0.0, 'ci_db': 0.0, 'upper': 0.0, 'lower': 0.0, 'setpoint_cz': 0.0, 'level': 0.0, 'in_offcomp': 0.0, 'src_mux': 0.0 }, # RPSPMC Units (i.e. Volt)
                        'scan':    { 'alpha': 0.0, 'slope' : { 'dzx': 0.0, 'dzy': 0.0, 'slew': 0.0, }, 'x': 0.0, 'y': 0.0, 'slew': 0.0, 'opts': 0.0, 'offset' : { 'x': 0.0, 'y': 0.0, 'z': 0.0 }}, # RPSPMC Units (i.e. Volt)
                        'time' :   0.0  # exact FPGA uptime. This is the FPGA time of last reading in seconds, 8ns resolution
                }

                #if self.Masyncio:
                #        # Acquire a asyncio lock
                #        self.mutex = asyncio.Lock()
                #else:
                # Serialize all PySHM and fast monitor SHM access from Python
                # worker threads. RLock avoids self-deadlock if a helper nests
                # through another gxsm call in the same thread. This is a
                # process-local lock; separate Python processes must still
                # coordinate externally or avoid concurrent GXSM SHM access.
                self.mutex = threading.RLock()

                # look for gxsm4 process and open PySHM -- external pyremote interface
                self.set_gxsm4_PID()

                # try open shared memory created by gxsm4 to access RPSPMC's monitors
                # look for gxsm rpspmc SHM monitoring block
                self.get_gxsm4rpspmc_shm_block()

                self.read_status()

        def version(self):
                """Return the PySHM bridge version string.

                Returns:
                    str: ``PYSHM_GXSM_PROCESS_VERSION``, e.g. "1.0.1".
                """
                return PYSHM_GXSM_PROCESS_VERSION

        def debug_print (self, vlevel, *message):
                """Print a message if the verbosity level is high enough.

                Args:
                    vlevel (int): Minimum ``self.verbose`` needed to print.
                    *message (object): Values passed to ``print``.

                Returns:
                    None.
                """
                if self.verbose >= vlevel:
                        print (*message)

        @contextmanager
        def pyshm_transaction_lock(self):
                """Context manager holding the cross-process PySHM file lock.

                Opens the lock file (once) and polls ``fcntl.flock(LOCK_EX | LOCK_NB)``
                every 50 ms; the lock is released on exit. Serializes PySHM transactions
                between separate Python processes.

                Yields:
                    None: While the exclusive lock is held.

                Raises:
                    TimeoutError: If the lock is not obtained within ``pyshm_file_lock_timeout_s``.
                """
                if self.pyshm_file_lock_fd is None:
                        self.pyshm_file_lock_fd = open(self.pyshm_file_lock_path, "a+")
                start_time = time.monotonic()
                while True:
                        try:
                                fcntl.flock(self.pyshm_file_lock_fd.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                                break
                        except BlockingIOError:
                                if time.monotonic() - start_time > self.pyshm_file_lock_timeout_s:
                                        raise TimeoutError(
                                                "Timed out after {:.1f}s waiting for GXSM PySHM global lock at {}.".format(
                                                        self.pyshm_file_lock_timeout_s,
                                                        self.pyshm_file_lock_path,
                                                )
                                        )
                                time.sleep(0.05)
                try:
                        yield
                finally:
                        fcntl.flock(self.pyshm_file_lock_fd.fileno(), fcntl.LOCK_UN)

        def wait_for_pyshm_cadence_locked(self):
                """Sleep so consecutive PySHM calls are at least ``pyshm_min_interval_s`` apart.

                Must be called with the file lock held. Reads the last completion time
                (monotonic s) stored in the lock file by any process and the local value.

                Returns:
                    None.
                """
                if self.pyshm_min_interval_s <= 0:
                        return
                last_completion = self._last_pyshm_completion_s
                try:
                        self.pyshm_file_lock_fd.seek(0)
                        text = self.pyshm_file_lock_fd.read().strip()
                        if text:
                                last_completion = max(last_completion, float(text))
                except Exception:
                        pass
                remaining = self.pyshm_min_interval_s - (time.monotonic() - last_completion)
                if remaining > 0:
                        time.sleep(remaining)

        def mark_pyshm_completion_locked(self):
                """Record the completion time of a PySHM transaction.

                Must be called with the file lock held. Stores ``time.monotonic()`` locally
                and overwrites the lock file content with it for other processes.

                Returns:
                    None.
                """
                now = time.monotonic()
                self._last_pyshm_completion_s = now
                try:
                        self.pyshm_file_lock_fd.seek(0)
                        self.pyshm_file_lock_fd.truncate(0)
                        self.pyshm_file_lock_fd.write("{:.9f}\n".format(now))
                        self.pyshm_file_lock_fd.flush()
                except Exception:
                        pass
        
        # find and set gxsm4 process id (PID) used for signaling or if given use specific PID
        # several gxsm4 instances (e.g. a test instance "gxsm4 -s", which skips PySHM): use the one that has the
        # PySHM block mapped -- signaling an instance without PySHM hangs the caller (2026-12-16)
        def set_gxsm4_PID(self, pid=0):
                """Find (or set) the gxsm4 process ID and map its PySHM block.

                With pid=0 the process list is scanned for "gxsm4"; an instance that has
                "gxsm4_py_shm_data_block" in /proc/<pid>/maps is preferred (signaling an
                instance without PySHM would hang the caller), else the last one found.
                Sets ``self.gxsm4pid`` and, if > 0, calls ``get_gxsm4pyshm_shm_block()``.

                Args:
                    pid (int, optional): Explicit gxsm4 PID, or 0 to search. Defaults to 0.

                Returns:
                    None.
                """
                self.gxsm4pid = pid

                if self.gxsm4pid == 0:
                        # search process list for gxsm4
                        found, with_shm = [], []
                        for proc in psutil.process_iter(['pid', 'name', 'cmdline']):
                                try:
                                        # Check if process name matches 'gxsm4'
                                        if proc.info['name'] == 'gxsm4':
                                                found.append(proc.info['pid'])
                                                try:
                                                        with open('/proc/{}/maps'.format(proc.info['pid'])) as mf:
                                                                if 'gxsm4_py_shm_data_block' in mf.read():
                                                                        with_shm.append(proc.info['pid'])
                                                except OSError:
                                                        pass
                                except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                                        pass
                        if with_shm:
                                self.gxsm4pid = with_shm[0]
                        elif found:
                                self.gxsm4pid = found[-1]
                        if len(found) > 1:
                                self.debug_print (0, 'several gxsm4 processes {}; PySHM owner: {} -> using PID {}'.format(
                                        found, with_shm or 'none', self.gxsm4pid))

                if self.gxsm4pid > 0:
                        self.debug_print (1, 'gxsm4 PID found: ', self.gxsm4pid)
                        self.noargs = "".encode('utf-8') # Empty PyObject
                        self.get_gxsm4pyshm_shm_block()
                else:
                        self.debug_print (1, 'No gxsm4 PID found. PySHM not available.')
                
        # Open SHM block from Gxsm4
        def get_gxsm4rpspmc_shm_block(self):
                """Map the existing "gxsm4rpspmc_monitors" shared memory block (read access only).

                Sets ``self.gxsm_shm`` and unregisters it from the resource tracker so this
                process never unlinks or closes it (gxsm4 owns it). Prints a hint if the
                block does not exist yet (gxsm4 not running or RPSPMC not connected).

                Returns:
                    None.
                """
                try:
                        self.gxsm_shm = shared_memory.SharedMemory(name='gxsm4rpspmc_monitors')
                        unregister(self.gxsm_shm._name, 'shared_memory')
                        #### do not close externally!!! gxsm4 manages: gxsm_shm.close()
                        self.debug_print (1, 'RPSPMC Monitor SHM: ', self.gxsm_shm)
                except FileNotFoundError:
                        self.debug_print (1, "SharedMemory(name='gxsm4rpspmc_monitors') is not available. Please start gxsm4 and connect RPSPMC.")

        def get_gxsm4pyshm_shm_block(self):
                """Map the existing "gxsm4_py_shm_data_block" PySHM segment and init the mappings.

                Sets ``self.gxsm_pyshm`` (unregistered from the resource tracker; never
                closed here) and calls ``init_pyshm_mappings()``, which performs one PySHM
                'help' call. Prints a hint if the block does not exist.

                Returns:
                    None.
                """
                try:
                        self.gxsm_pyshm = shared_memory.SharedMemory(name='gxsm4_py_shm_data_block')
                        unregister(self.gxsm_pyshm._name, 'shared_memory')
                        #### do not close externally!!! gxsm4 manages: gxsm_pyshm.close()
                        self.debug_print (1, 'PySHM: ', self.gxsm_pyshm)
                        self.init_pyshm_mappings()
                        
                except FileNotFoundError:
                        self.debug_print (1, "SharedMemory(name='gxsm4_py_shm_data_block') is not available. Please start gxsm4.")
                        
        def init_pyshm_mappings(self):
                """Reset the PySHM status word and list the available remote methods.

                Writes 0 (not busy) to the int64 status at byte offset 100, then calls
                gxsm 'help' (and with verbose >= 2 a test 'get' of dsp-fbs-bias).

                Returns:
                    list[str] | None: Method help strings from gxsm4, or None on a PySHM error code.
                """
                pyshm_status = np.frombuffer(self.gxsm_pyshm.buf, dtype=np.int64, count=1, offset=100)
                pyshm_status[0] = 0 # clear BUSY
                methods = self.exec_pyshm_method('help', ())
                self.debug_print (1, 'Reading Gxsm4 PySHM methods:')
                for m in methods:
                        self.debug_print (1, m)

                if self.verbose >= 2:
                        self.debug_print (1, 'Test Read of HwI Bias Entry:')
                        v = self.exec_pyshm_method('get', ('dsp-fbs-bias',))
                        self.debug_print (1, 'Return:', v)
                        
                return methods
                
        def exec_pyshm_method(self, method, args):
                """Execute one gxsm pyremote method in the gxsm4 process via PySHM.

                Holds ``self.mutex`` and the cross-process file lock, respects the minimum
                call interval, then writes the request into the PySHM block: method name
                (UTF-8, NUL-terminated) at offset 0, pickled args length (uint64) at offset
                128, pickled args at offset 136, status int64 at offset 100 set to 1 (busy).
                Sends SIGUSR1 to gxsm4 and polls the status every 0.5 ms until gxsm4 resets
                it (0 = OK, < 0 = error code, see ``METH_ERR_CODE``), then unpickles the
                result from offset 136. Whether the call changes instrument state depends
                only on the method invoked.

                Args:
                    method (str): gxsm pyremote method name, e.g. "get", "set", "rtquery", "get_slice".
                    args (tuple): Positional arguments; must be picklable and fit the SHM payload.

                Returns:
                    object: Unpickled return value of the gxsm method, or None if gxsm4 reported an error code.

                Raises:
                    RuntimeError: If PySHM is not mapped, or the returned pickle length is invalid.
                    ValueError: If the pickled arguments exceed the SHM payload size.
                    TimeoutError: If gxsm4 does not acknowledge within ``pyshm_timeout_s`` (or the file lock times out).
                """
                self.debug_print (1, 'exec_pyshm_method: {} ({}) '.format(method, args))
                #async with self.mutex:
                with self.mutex, self.pyshm_transaction_lock():
                        self.wait_for_pyshm_cadence_locked()
                        if not hasattr(self, "gxsm_pyshm"):
                                raise RuntimeError("GXSM4 PySHM is not available; cannot call gxsm.{}.".format(method))
                        pyshm_status = np.frombuffer(self.gxsm_pyshm.buf, dtype=np.int64, count=1, offset=100)
                        #while pyshm_status[0] == 1:
                        #        time.sleep(0.01)
                        #        self.debug_print (1, '** waiting, busy. ',  pyshm_status[0])
                        self.debug_print (2, 'Status: {}'.format(pyshm_status[0]))

                        # setup method name and pickled function arguments
                        pyshm_method = self.gxsm_pyshm.buf[0:len(method)+1]
                        pyshm_object_len = np.frombuffer(self.gxsm_pyshm.buf, dtype=np.uint64, count=1, offset=128)
                        method_bytes = method.encode('utf-8') + b'\x00'
                        pyshm_method[:] = method_bytes # set method name

                        # pickle arguments and copy to SHM
                        args_data =  pickle.dumps(args)
                        self.debug_print (2, 'args.len: {}'.format(len(args_data)))
                        max_payload_len = len(self.gxsm_pyshm.buf) - (128 + 8)
                        if len(args_data) > max_payload_len:
                                raise ValueError(
                                        "gxsm.{} argument pickle exceeds PySHM payload size: {} > {}".format(
                                                method,
                                                len(args_data),
                                                max_payload_len,
                                        )
                                )
                        pyshm_object_len[0] = len(args_data) # object size
                        self.gxsm_pyshm.buf[128+8 : 128+8+len(args_data)] = args_data

                        # mark status as BUSY: this is reset to =0 on the gxsm4 process side to acknlowedge task completion and valid return data in SHM
                        pyshm_status[0] = 1

                        # signal Gxsm4.PySHM using async kernel signal SIGUSR1
                        self.debug_print (2, 'signaling gxsm')
                        start_time = time.perf_counter()
                        os.kill(self.gxsm4pid, signal.SIGUSR1)

                        # wait for gxsm4 acknoleged completion and valid return pickle data in SHM
                        wms=0.0
                        n=100
                        while pyshm_status[0] == 1:
                                if time.perf_counter() - start_time > self.pyshm_timeout_s:
                                        raise TimeoutError(
                                                "Timed out after {:.1f}s waiting for gxsm.{} PySHM acknowledgement.".format(
                                                        self.pyshm_timeout_s,
                                                        method,
                                                )
                                        )
                                if wms > 100:
                                        n+=1
                                        if n > 100:
                                                n=0
                                                self.debug_print (1, 'waiting {} ** {}'.format(wms, pyshm_status[0]))
                                if pyshm_status[0] == 1:
                                        time.sleep (0.0005)
                                        wms+=0.5

                        end_time = time.perf_counter()
                        elapsed_time = 1e3*(end_time - start_time)
                        self.debug_print (1, 'Method >gxsm.{}< completed in ~{} ms. Elapsed time from signal: {:.1f} ms'.format(method, wms, elapsed_time))

                        if pyshm_status[0] < 0: # -1 ... -4: valid Error Codes
                                self.debug_print (0, 'SHM Method Result Error Code: {} => {}'.format(pyshm_status[0], METH_ERR_CODE[int(min(5,-pyshm_status[0]))]))
                                return
                        else:
                                if pyshm_status[0] == 0: # OK
                                        self.debug_print (2, 'SHM Method Result is Ready.')
                                else: # ???
                                        self.debug_print (0, 'SHM Method Result: Unexpected Completion Code: {}'.format(pyshm_status[0]))

                        pyshm_pickles_bytes_len = int(np.frombuffer(self.gxsm_pyshm.buf, dtype=np.uint64, count=1, offset=128)[0])
                        self.debug_print (1, 'return data len: {}'.format(pyshm_pickles_bytes_len))
                        max_payload_len = len(self.gxsm_pyshm.buf) - (128 + 8)
                        if pyshm_pickles_bytes_len < 0 or pyshm_pickles_bytes_len > max_payload_len:
                                raise RuntimeError(
                                        "gxsm.{} returned invalid PySHM pickle length: {} > {}".format(
                                                method,
                                                pyshm_pickles_bytes_len,
                                                max_payload_len,
                                        )
                                )
                        ret_payload = bytes(self.gxsm_pyshm.buf[128+8 : 128+8+pyshm_pickles_bytes_len])
                        ret = pickle.loads(ret_payload)
                        self.mark_pyshm_completion_locked()
                return ret

        ### PySHM wrapper functions for full PyRemote Gxsm4 level embedded python compatibility

        # Auto Code Draft Gen Script (run in gxsm console), needs manual editing!!
        """
        h=gxsm.help()
        for m in h:
	        d=m.split(':')
	        args=d[-1].split('(')[-1][:-1].replace('\'','')
	        args.replace(' as string','')
	        args.replace(' string','')
	        self.debug_print (1, "        # {}".format(d[-1]))
	        self.debug_print (1, "        def {}(self, {}):".format(d[0][5:-1], args))
	        self.debug_print (1, "                return self.exec_pyshm_method ('{}', ({},))".format(d[0][5:-1], args))
	        self.debug_print (1, )
	
	"""

        ### auto gen wrapper code to be edited and verified.
        ### edited to be python syntax compliant. help, get, set, get_probe tested OK.
        
        #  print gxsm.help ()
        def help(self):
                """List the gxsm pyremote methods (gxsm.help()).

                Read-only: does not change instrument or GUI state.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Returns:
                    list[str] | None: One help/signature string per method.
                """
                return self.exec_pyshm_method ('help', ())

        #  gxsm.set ('refname','value as string')
        def set(self, refname, value):
                """Set a gxsm4 entry by remote ref-name (gxsm.set).

                Writes the GUI/hardware parameter: changes instrument state (e.g. bias, setpoint).
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Args:
                    refname (str): Entry ref-name, e.g. "dsp-fbs-bias".
                    value (str | float | int): New value; non-strings are converted with ``str()``.

                Returns:
                    object: gxsm4 return value (usually None or a status), None on a PySHM error code.
                """
                if isinstance(value, str):
                        return self.exec_pyshm_method ('set', (refname, value,))
                else:
                        return self.exec_pyshm_method ('set', (refname, str(value),))

        #  Get Gxsm entry as value, see list_refnames. gxsm.get ('refname')
        def get(self, refname):
                """Get a gxsm4 entry value by ref-name (gxsm.get).

                Read-only: does not change instrument or GUI state.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Args:
                    refname (str): Entry ref-name, e.g. "dsp-fbs-bias"; see ``list_refnames()``.

                Returns:
                    float | None: Entry value in the entry's display unit.
                """
                return self.exec_pyshm_method ('get', (refname,))

        #  Get Gxsm entry as string. gxsm.gets ('refname')
        def gets(self, refname):
                """Get a gxsm4 entry as formatted string (gxsm.gets).

                Read-only: does not change instrument or GUI state.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Args:
                    refname (str): Entry ref-name.

                Returns:
                    str | None: Entry text as shown in the GUI.
                """
                return self.exec_pyshm_method ('gets', (refname,))

        #  pointer hover over Gxsm-Entry to see tooltip with ref-name). print gxsm.list_refnames ()
        def list_refnames(self):
                """List all remote-controllable entry ref-names.

                Read-only: does not change instrument or GUI state.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Returns:
                    list[str] | None: Ref-names usable with get/set/gets.
                """
                return self.exec_pyshm_method ('list_refnames', ())

        #  gxsm.action('action')
        def action(self, action):
                """Trigger a gxsm4 GUI action/button by id (gxsm.action).

                Live action: may start probes, GVPs or other instrument operations.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Args:
                    action (str): Action id, e.g. "DSP_VP_VP_EXECUTE"; see ``list_actions()``.

                Returns:
                    object: gxsm4 return value (usually None or a status), None on a PySHM error code.
                """
                return self.exec_pyshm_method ('action', (action,))

        #  print gxsm.list_actions ()
        def list_actions(self):
                """List all remote-triggerable action ids.

                Read-only: does not change instrument or GUI state.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Returns:
                    list[str] | None: Action ids usable with ``action()``.
                """
                return self.exec_pyshm_method ('list_actions', ())

        #  svec[3] = gxsm.rtquery(what as string, one of 'X|Y|Z|xy|zxy|o|f|s|i|U') 
        def rtquery(self, what):
                """Real-time query of hardware monitors (gxsm.rtquery).

                Read-only: does not change instrument or GUI state.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Args:
                    what (str): One of 'X', 'Y', 'Z', 'xy', 'zxy', 'o', 'f', 's', 'i', 'U'; e.g. 'f' dFreq (Hz),
                        'z' Z (HV V), 's' status (Sall, Sspm, Sgvp).

                Returns:
                    list[float] | tuple | None: Three-element vector (svec[3]) for the requested quantity.
                """
                return self.exec_pyshm_method ('rtquery', (what,))

        #  RTQuery Current Scanline.
        def y_current(self):
                """Return the current scan line index (RTQuery current scanline).

                Read-only: does not change instrument or GUI state.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Returns:
                    int | float | None: Current scan line y index.
                """
                return self.exec_pyshm_method ('y_current', ())

        #  gxsm.moveto_scan_xy (x,y)
        def moveto_scan_xy(self, x,y):
                """Move the tip to local scan coordinates (gxsm.moveto_scan_xy).

                Live action: moves the tip in ScanX/ScanY; only allowed when not scanning.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Args:
                    x (float): Local scan X in A.
                    y (float): Local scan Y in A.

                Returns:
                    object: gxsm4 return value (usually None or a status), None on a PySHM error code.
                """
                return self.exec_pyshm_method ('moveto_scan_xy', (x,y,))

        #  gxsm.createscan (ch,nx,ny,nv pixels, rx,ry in A, array.array('l', [...]), append)
        def createscan(self, ch, nx,ny,nv, rx,ry, np_array1d, append=False):
                """Create (or append to) a scan in a channel from integer data (gxsm.createscan).

                Changes GUI data: creates/overwrites the scan in channel ch.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Args:
                    ch (int): Target channel index.
                    nx (int): Pixels in X.
                    ny (int): Pixels in Y.
                    nv (int): Number of layers (values).
                    rx (float): Range X in A.
                    ry (float): Range Y in A.
                    np_array1d (array.array | np.ndarray, shape (nx*ny*nv,), int): Flattened data ('l' array).
                    append (bool, optional): Append as new time frame. Defaults to False.

                Returns:
                    object: gxsm4 return value (usually None or a status), None on a PySHM error code.
                """
                return self.exec_pyshm_method ('createscan', (ch, nx,ny,nv, rx,ry, np_array1d, append,))

        #  gxsm.createscan (ch,nx,ny,nv pixels, rx,ry in A, array.array('f', [...]), append)
        def createscanf(self, ch, nx,ny,nv, rx,ry, array1d, append):
                """Create (or append to) a scan in a channel from float data (gxsm.createscanf).

                Changes GUI data: creates/overwrites the scan in channel ch.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Args:
                    ch (int): Target channel index.
                    nx (int): Pixels in X.
                    ny (int): Pixels in Y.
                    nv (int): Number of layers.
                    rx (float): Range X in A.
                    ry (float): Range Y in A.
                    array1d (array.array | np.ndarray, shape (nx*ny*nv,), float): Flattened data ('f' array).
                    append (bool): Append as new time frame.

                Returns:
                    object: gxsm4 return value (usually None or a status), None on a PySHM error code.
                """
                return self.exec_pyshm_method ('createscanf', (ch, nx,ny,nv, rx,ry, array1d, append,))

        #  UnitId string','Label string')
        def get_scan_unit(self):
                """Get scan unit information (gxsm.get_scan_unit).

                Read-only: does not change instrument or GUI state.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Returns:
                    object: Unit id / label information as returned by gxsm4.
                """
                return self.exec_pyshm_method ('get_scan_unit', ())

        #  gxsm.set_scan_unit (ch,axis='X|Y|Z|L|T','UnitId string','Label string')
        def set_scan_unit(self, ch, axis, UnitId, label):
                """Set the unit of a scan axis (gxsm.set_scan_unit).

                Changes scan metadata in the GUI.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Args:
                    ch (int): Channel index.
                    axis (str): 'X', 'Y', 'Z', 'L' or 'T'.
                    UnitId (str): gxsm unit id string.
                    label (str): Axis label.

                Returns:
                    object: gxsm4 return value (usually None or a status), None on a PySHM error code.
                """
                return self.exec_pyshm_method ('set_scan_unit', (ch, axis, UnitId, label,))

        #  gxsm.set_scan_lookup (ch,'X|Y|L',start,end)
        def set_scan_lookup(self, ch, axis, start,end):
                """Set a linear coordinate lookup for a scan axis (gxsm.set_scan_lookup).

                Changes scan metadata in the GUI.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Args:
                    ch (int): Channel index.
                    axis (str): 'X', 'Y' or 'L'.
                    start (float): Value at the first index.
                    end (float): Value at the last index.

                Returns:
                    object: gxsm4 return value (usually None or a status), None on a PySHM error code.
                """
                return self.exec_pyshm_method ('set_scan_lookup', (ch, axis, start,end,))

        #  [rx,ry,x0,y0,alpha]=gxsm.get_geometry (ch)
        def get_geometry(self, ch):
                """Get the scan geometry of a channel (gxsm.get_geometry).

                Read-only: does not change instrument or GUI state.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Args:
                    ch (int): Channel index.

                Returns:
                    list[float] | None: [rx, ry, x0, y0, alpha]: ranges and offsets in A, rotation in deg.
                """
                return self.exec_pyshm_method ('get_geometry', (ch,))

        #  [dx,dy,dz,dl]=gxsm.get_differentials (ch)
        def get_differentials(self, ch):
                """Get the pixel differentials of a channel (gxsm.get_differentials).

                Read-only: does not change instrument or GUI state.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Args:
                    ch (int): Channel index.

                Returns:
                    list[float] | None: [dx, dy, dz, dl]: step sizes per pixel / per data unit (A).
                """
                return self.exec_pyshm_method ('get_differentials', (ch,))

        #  [nx,ny,nv,nt]=gxsm.get_dimensions (ch)
        def get_dimensions(self, ch):
                """Get the data dimensions of a channel (gxsm.get_dimensions).

                Read-only: does not change instrument or GUI state.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Args:
                    ch (int): Channel index.

                Returns:
                    list[int] | None: [nx, ny, nv, nt]: pixels X, lines Y, layers, time frames.
                """
                return self.exec_pyshm_method ('get_dimensions', (ch,))

        #  [VX,VY,VZ, V2XAV,V2YAV,V2ZAV]=gxsm.get_instrument_gains ()
        def get_instrument_gains(self):
                """Get piezo sensitivities and HV amplifier gains (gxsm.get_instrument_gains).

                Read-only: does not change instrument or GUI state.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Returns:
                    list[float] | None: [VX, VY, VZ, V2XAV, V2YAV, V2ZAV]: HV gains and A/V conversion factors.
                """
                return self.exec_pyshm_method ('get_instrument_gains', ())

        #  value=gxsm.get_data_pkt (ch, x, y, v, t)
        def get_data_pkt(self, ch, x, y, v, t):
                """Read one data value of a scan (gxsm.get_data_pkt).

                Read-only: does not change instrument or GUI state.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Args:
                    ch (int): Channel index.
                    x (int): Pixel X index.
                    y (int): Line index.
                    v (int): Layer index.
                    t (int): Time frame index.

                Returns:
                    float | None: Data value in the channel's Z unit.
                """
                return self.exec_pyshm_method ('get_data_pkt', (ch, x, y, v, t,))

        #  gxsm.put_data_pkt (value, ch, x, y, v, t)
        def put_data_pkt(self, value, ch, x, y, v, t):
                """Write one data value into a scan (gxsm.put_data_pkt).

                Changes GUI scan data.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Args:
                    value (float): Value to write.
                    ch (int): Channel index.
                    x (int): Pixel X index.
                    y (int): Line index.
                    v (int): Layer index.
                    t (int): Time frame index.

                Returns:
                    object: gxsm4 return value (usually None or a status), None on a PySHM error code.
                """
                return self.exec_pyshm_method ('put_data_pkt', (value, ch, x, y, v, t,))

        #  [nx,ny,array]=gxsm.get_slice (ch, v, t, yi, yn)
        def get_slice(self, ch, v, t, yi, yn):
                """Read a block of scan lines (gxsm.get_slice).

                Read-only: does not change instrument or GUI state. Large payload; use moderate
                chunks and avoid during running actions.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Args:
                    ch (int): Channel index.
                    v (int): Layer index.
                    t (int): Time frame index.
                    yi (int): First line index.
                    yn (int): Number of lines.

                Returns:
                    np.ndarray | list | None: Array of shape (yn, nx), float, as unpickled from gxsm4
                    (callers copy it into a local float64 array).
                """
                return self.exec_pyshm_method ('get_slice', (ch, v, t, yi, yn,))

        #  [nv,ny,array]=gxsm.get_slice_v (ch, x, t, yi, yn)
        def get_slice_v(self, ch, x, t, yi, yn):
                """Read a v-layer slice at fixed x (gxsm.get_slice_v).

                Read-only: does not change instrument or GUI state.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Args:
                    ch (int): Channel index.
                    x (int): Pixel X index.
                    t (int): Time frame index.
                    yi (int): First line index.
                    yn (int): Number of lines.

                Returns:
                    np.ndarray | list | None: Array of shape (yn, nv), float.
                """
                return self.exec_pyshm_method ('get_slice_v', (ch, x, t, yi, yn,))

        #  Get Probe Event Data from Scan in channel ch, nth: [sets, labels, units, position[x,y,ix,iy]]=gxsm.get_probe_event (ch, nth)  ** if nth>existing, returns #probe events, nth=-99: removes all events
        def get_probe_event(self, ch, nth):
                """Get probe event data attached to a scan (gxsm.get_probe_event).

                Read-only, except nth=-99 which removes all probe events from the scan.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Args:
                    ch (int): Channel index.
                    nth (int): Event index; -1 = last; larger than existing returns the event count; -99 removes all.

                Returns:
                    list | int | None: [sets, labels, units, position[x, y, ix, iy]] with sets as
                    np.ndarray (n_signals, n_points); or the number of events.
                """
                return self.exec_pyshm_method ('get_probe_event', (ch, nth,))
        
        #  gxsm.set_global_share_parameter (key, x)
        def set_global_share_parameter(self, key, x):
                """Set a global shared parameter in gxsm4 (gxsm.set_global_share_parameter).

                Changes gxsm4 internal state.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Args:
                    key (str): Parameter key.
                    x (float): Value.

                Returns:
                    object: gxsm4 return value (usually None or a status), None on a PySHM error code.
                """
                return self.exec_pyshm_method ('set_global_share_parameter', (key, x,))

        #  x=gxsm.get_x_lookup (ch, i)
        def get_x_lookup(self, ch, i):
                """Get the X coordinate of pixel index i (gxsm.get_x_lookup).

                Read-only: does not change instrument or GUI state.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Args:
                    ch (int): Channel index.
                    i (int): Pixel index.

                Returns:
                    float | None: X coordinate in A.
                """
                return self.exec_pyshm_method ('get_x_lookup', (ch, i,))

        #  y=gxsm.get_y_lookup (ch, i)
        def get_y_lookup(self, ch, i):
                """Get the Y coordinate of line index i (gxsm.get_y_lookup).

                Read-only: does not change instrument or GUI state.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Args:
                    ch (int): Channel index.
                    i (int): Line index.

                Returns:
                    float | None: Y coordinate in A.
                """
                return self.exec_pyshm_method ('get_y_lookup', (ch, i,))

        #  v=gxsm.get_v_lookup (ch, i)
        def get_v_lookup(self, ch, i):
                """Get the layer coordinate of index i (gxsm.get_v_lookup).

                Read-only: does not change instrument or GUI state.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Args:
                    ch (int): Channel index.
                    i (int): Layer index.

                Returns:
                    float | None: Layer value (e.g. V).
                """
                return self.exec_pyshm_method ('get_v_lookup', (ch, i,))

        #  x=gxsm.get_x_lookup (ch, i, v)
        def set_x_lookup(self, ch, i, v):
                """Set the X coordinate of pixel index i (gxsm.set_x_lookup).

                Changes scan metadata.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Args:
                    ch (int): Channel index.
                    i (int): Pixel index.
                    v (float): New X value.

                Returns:
                    object: gxsm4 return value (usually None or a status), None on a PySHM error code.
                """
                return self.exec_pyshm_method ('set_x_lookup', (ch, i, v,))

        #  y=gxsm.get_y_lookup (ch, i, v)
        def set_y_lookup(self, ch, i, v):
                """Set the Y coordinate of line index i (gxsm.set_y_lookup).

                Changes scan metadata.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Args:
                    ch (int): Channel index.
                    i (int): Line index.
                    v (float): New Y value.

                Returns:
                    object: gxsm4 return value (usually None or a status), None on a PySHM error code.
                """
                return self.exec_pyshm_method ('set_y_lookup', (ch, i, v,))

        #  v=gxsm.get_v_lookup (ch, i, v)
        def set_v_lookup(self, ch, i, v):
                """Set the layer coordinate of index i (gxsm.set_v_lookup).

                Changes scan metadata.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Args:
                    ch (int): Channel index.
                    i (int): Layer index.
                    v (float): New layer value.

                Returns:
                    object: gxsm4 return value (usually None or a status), None on a PySHM error code.
                """
                return self.exec_pyshm_method ('set_v_lookup', (ch, i, v,))

        #  [type, x,y,..]=gxsm.get_object (ch, n)
        def get_object(self, ch, n):
                """Get the n-th view object (marker, rectangle, ...) of a channel (gxsm.get_object).

                Read-only: does not change instrument or GUI state.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Args:
                    ch (int): Channel index.
                    n (int): Object index.

                Returns:
                    list | None: [type, x, y, ...] object description (coordinates in pixels/A as gxsm4 reports).
                """
                return self.exec_pyshm_method ('get_object', (ch, n,))

        #  gxsm.add_marker_object (ch, label=str|'xy'|'Rectangle-id', mgrp=0..5|-1, x=ix,y=iy, size)
        def add_marker_object(self, ch, label, mgrp, ix,iy, size):
                """Add a marker object to a channel view (gxsm.add_marker_object).

                Changes the GUI view objects.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Args:
                    ch (int): Channel index.
                    label (str): Label, 'xy' or 'Rectangle-id'.
                    mgrp (int): Marker group 0..5, or -1.
                    ix (int): Pixel X.
                    iy (int): Pixel Y.
                    size (float): Marker size.

                Returns:
                    object: gxsm4 return value (usually None or a status), None on a PySHM error code.
                """
                return self.exec_pyshm_method ('add_marker_object', (ch, label, mgrp, ix,iy, size,))

        #  gxsm.marker_getobject_action (ch, objnameid, action='REMOVE'|'REMOVE-ALL'|'GET_COORDS'|'SET-OFFSET')
        def marker_getobject_action(self, ch, objnameid, action):
                """Apply an action to a view object (gxsm.marker_getobject_action).

                'GET_COORDS' only reads; 'REMOVE', 'REMOVE-ALL', 'SET-OFFSET' change the view or the scan offset.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Args:
                    ch (int): Channel index.
                    objnameid (str): Object name/id.
                    action (str): 'REMOVE', 'REMOVE-ALL', 'GET_COORDS' or 'SET-OFFSET'.

                Returns:
                    object: Action result (e.g. coordinates for GET_COORDS), None on error.
                """
                return self.exec_pyshm_method ('marker_getobject_action', (ch, objnameid, action,))

        #  Start Scan.
        def startscan(self):
                """Start a scan (gxsm.startscan).

                Live action: starts scanning.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Returns:
                    object: gxsm4 return value (usually None or a status), None on a PySHM error code.
                """
                return self.exec_pyshm_method ('startscan', ())

        #  Stop Scan.
        def stopscan(self):
                """Stop the running scan (gxsm.stopscan).

                Live action: stops scanning.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Returns:
                    object: gxsm4 return value (usually None or a status), None on a PySHM error code.
                """
                return self.exec_pyshm_method ('stopscan', ())

        #  no scan in progress, else current line index.
        def waitscan(self):
                """Query scan progress (gxsm.waitscan).

                Read-only: does not change instrument or GUI state.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Returns:
                    int | None: Current line index while scanning, else a value indicating no scan in progress.
                """
                return self.exec_pyshm_method ('waitscan', ())

        #  Scaninit.
        def scaninit(self):
                """Initialize a scan (gxsm.scaninit).

                Changes scan state.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Returns:
                    object: gxsm4 return value (usually None or a status), None on a PySHM error code.
                """
                return self.exec_pyshm_method ('scaninit', ())

        #  Scanupdate.
        def scanupdate(self):
                """Update scan parameters/hardware (gxsm.scanupdate).

                Writes scan settings to hardware.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Returns:
                    object: gxsm4 return value (usually None or a status), None on a PySHM error code.
                """
                return self.exec_pyshm_method ('scanupdate', ())

        #  Scanylookup.
        def scanylookup(self):
                """Compute the scan Y lookup (gxsm.scanylookup).

                Changes scan state.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Returns:
                    object: gxsm4 return value (usually None or a status), None on a PySHM error code.
                """
                return self.exec_pyshm_method ('scanylookup', ())

        #  Scan line.
        def scanline(self):
                """Execute a single scan line (gxsm.scanline).

                Live action.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Returns:
                    object: gxsm4 return value (usually None or a status), None on a PySHM error code.
                """
                return self.exec_pyshm_method ('scanline', ())

        #  Auto Save Scans. gxsm.autosave (). Returns current scanline y index and file name(s) if scanning.
        def autosave(self):
                """Auto-save scans (gxsm.autosave).

                Writes scan files to disk.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Returns:
                    object: Current scan line y index and file name(s) if scanning.
                """
                return self.exec_pyshm_method ('autosave', ())

        #  Auto Update Scans. gxsm.autoupdate (). Returns current scanline y index and file name(s) if scanning.
        def autoupdate(self):
                """Auto-update scans (gxsm.autoupdate).

                Updates the GUI scan files/views.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Returns:
                    object: Current scan line y index and file name(s) if scanning.
                """
                return self.exec_pyshm_method ('autoupdate', ())

        #  gxsm.save ()
        def save(self):
                """Save all scans (gxsm.save).

                Writes scan files to disk.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Returns:
                    object: gxsm4 return value (usually None or a status), None on a PySHM error code.
                """
                return self.exec_pyshm_method ('save', ())

        #  gxsm.saveas (ch, 'path/fname.nc')
        def saveas(self, ch, fname):
                """Save a channel to a file (gxsm.saveas).

                Writes a file to disk.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Args:
                    ch (int): Channel index.
                    fname (str): Output path, e.g. 'path/fname.nc'.

                Returns:
                    object: gxsm4 return value (usually None or a status), None on a PySHM error code.
                """
                return self.exec_pyshm_method ('saveas', (ch, fname,))

        #  gxsm.load (ch, 'path/fname.nc')
        def load(self, ch, fnamec):
                """Load a file into a channel (gxsm.load).

                Changes GUI data: replaces the channel's scan.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).
                Note: the body passes the undefined name ``fname``, so this wrapper currently
                raises NameError.

                Args:
                    ch (int): Channel index.
                    fnamec (str): Path of the .nc file to load.

                Returns:
                    object: gxsm4 return value (usually None or a status), None on a PySHM error code.
                """
                return self.exec_pyshm_method ('load', (ch, fname,))

        #  gxsm.export (ch, 'fname')
        def export(self, ch, fname):
                """Export a channel to a foreign file format (gxsm.export).

                Writes a file to disk.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Args:
                    ch (int): Channel index.
                    fname (str): Output path; the extension selects the format.

                Returns:
                    object: gxsm4 return value (usually None or a status), None on a PySHM error code.
                """
                return self.exec_pyshm_method ('export', (ch, fname,))

        #  gxsm.import (ch, 'fname') ### NOTE: CAN NOT USE reserved name 'import' for function def
        def data_import(self, ch, fname):
                """Import a foreign file into a channel (gxsm.import).

                Changes GUI data. Named data_import because 'import' is reserved.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Args:
                    ch (int): Channel index.
                    fname (str): Input path.

                Returns:
                    object: gxsm4 return value (usually None or a status), None on a PySHM error code.
                """
                return self.exec_pyshm_method ('import', (ch, fname,))

        #  gxsm.save_drawing (ch, time, layer, 'path/fname.png|pdf|svg')
        def save_drawing(self, ch, time, layer, fname):
                """Save the channel view drawing as image (gxsm.save_drawing).

                Writes a file to disk.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Args:
                    ch (int): Channel index.
                    time (int): Time frame index.
                    layer (int): Layer index.
                    fname (str): Output path, '.png', '.pdf' or '.svg'.

                Returns:
                    object: gxsm4 return value (usually None or a status), None on a PySHM error code.
                """
                return self.exec_pyshm_method ('save_drawing', (ch, time, layer, fname,))

        #  gxsm.set_view_indices (ch, time, layer)
        def set_view_indices(self, ch, time, layer):
                """Set the displayed time frame and layer of a channel (gxsm.set_view_indices).

                Changes the GUI view.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Args:
                    ch (int): Channel index.
                    time (int): Time frame index.
                    layer (int): Layer index.

                Returns:
                    object: gxsm4 return value (usually None or a status), None on a PySHM error code.
                """
                return self.exec_pyshm_method ('set_view_indices', (ch, time, layer,))

        #  gxsm.autodisplay ()
        def autodisplay(self):
                """Auto-scale the display of the active channel (gxsm.autodisplay).

                Changes the GUI view.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Returns:
                    object: gxsm4 return value (usually None or a status), None on a PySHM error code.
                """
                return self.exec_pyshm_method ('autodisplay', ())

        #  filename = gxsm.chfname (ch)
        def chfname(self, ch):
                """Get the file name of a channel (gxsm.chfname).

                Read-only: does not change instrument or GUI state.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Args:
                    ch (int): Channel index.

                Returns:
                    str | None: File name of the channel's scan.
                """
                return self.exec_pyshm_method ('chfname', (ch,))

        #  info = gxsm.chinfo (ch)   /  gxsm.chinfo () -> all channels
        def chinfo(self, ch=-1):
                """Get the Channel Selector setup of a channel (gxsm.chinfo, gxsm4 from 2026-12-22 on).

                Read-only: does not change instrument or GUI state.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Args:
                    ch (int, optional): channel index (0-based); -1 = all channels. Defaults to -1.

                Returns:
                    dict | list[dict] | None: per channel 'ch', 'mode' ('Off', 'Active', 'On', 'Math', 'X' or
                    'Source'), 'mode_id', 'view' ('No', 'Grey 2D', 'Surface 3D'), 'dir' ('->', '<-', '2>', '<2'),
                    'as' (int, 1 = autosave on), 'active', 'master', 'has_scan' (int 0/1), 'source' (HwI signal
                    name, e.g. 'ZS-Topo'), 'source_label', 'source_unit', 'source_mask' (hex str), 'source_pos'
                    (int, -1 = none), 'title' (e.g. 'X+ Current'), 'z_unit', 'filename' (str, '' if none);
                    None on a gxsm error (e.g. an older gxsm4 without chinfo).
                """
                return self.exec_pyshm_method ('chinfo', (ch,))

        #  ret = gxsm.screenshot_window ('title regex', 'path.png' [, scale])
        def screenshot_window(self, title_regex, path, scale=0.0):
                """Save a PNG of a gxsm4 window's content (gxsm.screenshot_window, gxsm4 from 2026-12-22 on).

                Read-only: renders the window with the GTK4 snapshot API; changes no instrument or GUI state.
                Transport: one PySHM transaction via ``exec_pyshm_method``.

                Args:
                    title_regex (str): regular expression matched against the visible window titles (first match).
                    path (str): PNG file to write (path as seen by the gxsm4 process).
                    scale (float, optional): render scale; 0 = the window's scale factor. Defaults to 0.0.

                Returns:
                    int | None: 0 ok, -1 bad arguments, -2 no visible window matches, -3 render/save failed;
                    None on an older gxsm4 without this method.
                """
                return self.exec_pyshm_method ('screenshot_window', (title_regex, path, float(scale)))

        #  titles = gxsm.list_windows ()
        def list_windows(self):
                """Titles of all visible gxsm4 windows (gxsm.list_windows, gxsm4 from 2026-12-22 on). Read-only.

                Returns:
                    list[str] | None: window titles; None on an older gxsm4.
                """
                r = self.exec_pyshm_method ('list_windows', ())
                return None if r is None else [t for t in str(r).split("\n") if t]

        #  gxsm.chmodea (ch)
        def chmodea(self, ch):
                """Set channel mode to Active (gxsm.chmodea).

                Changes channel configuration.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Args:
                    ch (int): Channel index.

                Returns:
                    object: gxsm4 return value (usually None or a status), None on a PySHM error code.
                """
                return self.exec_pyshm_method ('chmodea', (ch,))

        #  gxsm.chmodex (ch)
        def chmodex(self, ch):
                """Set channel mode to X (gxsm.chmodex).

                Changes channel configuration.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Args:
                    ch (int): Channel index.

                Returns:
                    object: gxsm4 return value (usually None or a status), None on a PySHM error code.
                """
                return self.exec_pyshm_method ('chmodex', (ch,))

        #  gxsm.chmodem (ch)
        def chmodem(self, ch):
                """Set channel mode to Math (gxsm.chmodem).

                Changes channel configuration.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Args:
                    ch (int): Channel index.

                Returns:
                    object: gxsm4 return value (usually None or a status), None on a PySHM error code.
                """
                return self.exec_pyshm_method ('chmodem', (ch,))

        #  gxsm.chmoden (ch,n)
        def chmoden(self, ch,n):
                """Set channel mode to data source n (gxsm.chmoden).

                Changes channel configuration.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Args:
                    ch (int): Channel index.
                    n (int): Mode/source number.

                Returns:
                    object: gxsm4 return value (usually None or a status), None on a PySHM error code.
                """
                return self.exec_pyshm_method ('chmoden', (ch,n,))

        #  gxsm.chmodeno (ch)
        def chmodeno(self, ch):
                """Set channel mode to No/off (gxsm.chmodeno).

                Changes channel configuration.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Args:
                    ch (int): Channel index.

                Returns:
                    object: gxsm4 return value (usually None or a status), None on a PySHM error code.
                """
                return self.exec_pyshm_method ('chmodeno', (ch,))

        #  gxsm.chmode1d (ch)
        def chview1d(self, ch):
                """Set channel view to 1D profile (gxsm.chview1d).

                Changes the GUI view.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Args:
                    ch (int): Channel index.

                Returns:
                    object: gxsm4 return value (usually None or a status), None on a PySHM error code.
                """
                return self.exec_pyshm_method ('chview1d', (ch,))

        #  gxsm.chmode2d (ch)
        def chview2d(self, ch):
                """Set channel view to 2D image (gxsm.chview2d).

                Changes the GUI view.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Args:
                    ch (int): Channel index.

                Returns:
                    object: gxsm4 return value (usually None or a status), None on a PySHM error code.
                """
                return self.exec_pyshm_method ('chview2d', (ch,))

        #  gxsm.chmode3d (ch)
        def chview3d(self, ch):
                """Set channel view to 3D surface (gxsm.chview3d).

                Changes the GUI view.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Args:
                    ch (int): Channel index.

                Returns:
                    object: gxsm4 return value (usually None or a status), None on a PySHM error code.
                """
                return self.exec_pyshm_method ('chview3d', (ch,))

        #  Quick.
        def quick(self):
                """Set view scaling to Quick (gxsm.quick).

                Changes the GUI view.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Returns:
                    object: gxsm4 return value (usually None or a status), None on a PySHM error code.
                """
                return self.exec_pyshm_method ('quick', ())

        #  Direct.
        def direct(self):
                """Set view scaling to Direct (gxsm.direct).

                Changes the GUI view.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Returns:
                    object: gxsm4 return value (usually None or a status), None on a PySHM error code.
                """
                return self.exec_pyshm_method ('direct', ())

        #  Log.
        def log(self):
                """Set view scaling to Log (gxsm.log).

                Changes the GUI view.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Returns:
                    object: gxsm4 return value (usually None or a status), None on a PySHM error code.
                """
                return self.exec_pyshm_method ('log', ())

        #  Crop (ch-src, ch-dst)
        def crop(self, src, dst):
                """Crop the source channel into the destination channel (gxsm.crop).

                Changes GUI data.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Args:
                    src (int): Source channel index.
                    dst (int): Destination channel index.

                Returns:
                    object: gxsm4 return value (usually None or a status), None on a PySHM error code.
                """
                return self.exec_pyshm_method ('crop', (src, dst,))

        #  UnitBZ.
        def unitbz(self):
                """Set display unit to BZ (gxsm.unitbz).

                Changes the GUI unit setting.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Returns:
                    object: gxsm4 return value (usually None or a status), None on a PySHM error code.
                """
                return self.exec_pyshm_method ('unitbz', ())

        #  UnitVolt.
        def unitvolt(self):
                """Set display unit to Volt (gxsm.unitvolt).

                Changes the GUI unit setting.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Returns:
                    object: gxsm4 return value (usually None or a status), None on a PySHM error code.
                """
                return self.exec_pyshm_method ('unitvolt', ())

        #  UniteV.
        def unitev(self):
                """Set display unit to eV (gxsm.unitev).

                Changes the GUI unit setting.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Returns:
                    object: gxsm4 return value (usually None or a status), None on a PySHM error code.
                """
                return self.exec_pyshm_method ('unitev', ())

        #  UnitS.
        def units(self):
                """Set display unit to S (gxsm.units).

                Changes the GUI unit setting.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Returns:
                    object: gxsm4 return value (usually None or a status), None on a PySHM error code.
                """
                return self.exec_pyshm_method ('units', ())

        #  Echo string to terminal. gxsm.echo('hello gxsm to terminal') 
        def echo(self, text):
                """Echo a string to the gxsm4 terminal (gxsm.echo).

                No instrument change.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Args:
                    text (str): Text to print.

                Returns:
                    object: gxsm4 return value (usually None or a status), None on a PySHM error code.
                """
                return self.exec_pyshm_method ('echo', (text,))

        #  gxsm.logev ('hello gxsm to logfile/monitor') 
        def logev(self, text):
                """Write a string to the gxsm4 log file/monitor (gxsm.logev).

                Appends to the gxsm4 log.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Args:
                    text (str): Log text.

                Returns:
                    object: gxsm4 return value (usually None or a status), None on a PySHM error code.
                """
                return self.exec_pyshm_method ('logev', (text,))

        #  gxsm.progress ('Calculating...', fraction) 
        def progress(self):
                """Call gxsm.progress without arguments.

                The gxsm4 signature is progress('text', fraction), but this wrapper passes no arguments.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Returns:
                    object: gxsm4 return value (usually None or a status), None on a PySHM error code.
                """
                return self.exec_pyshm_method ('progress', ())

        #  Add Layerinformation to active scan. gxsm.add_layerinformation('Text',ch)
        def add_layerinformation(self, text,ch):
                """Add a layer information text to a channel's scan (gxsm.add_layerinformation).

                Changes scan metadata.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Args:
                    text (str): Information text.
                    ch (int): Channel index.

                Returns:
                    object: gxsm4 return value (usually None or a status), None on a PySHM error code.
                """
                return self.exec_pyshm_method ('add_layerinformation', (text,ch,))

        #  Da0. -- N/A for SRanger -- obsoleted
        def da0(self, ch):
                """Obsolete DA0 call (gxsm.da0); not available for SRanger/RPSPMC.

                Legacy.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Args:
                    ch (int): Channel index.

                Returns:
                    object: gxsm4 return value (usually None or a status), None on a PySHM error code.
                """
                return self.exec_pyshm_method ('da0', (ch,))

        #  Generic Action Signal-Emit to GUI: Action-String. 
        def signal_emit(self, action):
                """Emit a generic GUI action signal by action string (gxsm.signal_emit).

                May trigger live actions, like ``action()``.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Args:
                    action (str): Action string.

                Returns:
                    object: gxsm4 return value (usually None or a status), None on a PySHM error code.
                """
                return self.exec_pyshm_method ('signal_emit', (action,))

        #  gxsm.sleep (N/10 s) -- obsoleted, use python time.sleep(sec)!
        def sleep(self, tenths):
                """Obsolete gxsm-side sleep (gxsm.sleep); use time.sleep instead.

                Blocks the gxsm4 PySHM handler for the given time.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Args:
                    tenths (int): Sleep time in 0.1 s units.

                Returns:
                    object: gxsm4 return value (usually None or a status), None on a PySHM error code.
                """
                return self.exec_pyshm_method ('sleep', (tenths,))

        #  gxsm.set_sc_label (id [1..8],'value as string') Manage Scan Control Entry Labels
        def set_sc_label(self, id, text):
                """Set a scan control entry label (gxsm.set_sc_label).

                Changes a GUI label.
                Transport: one PySHM transaction via ``exec_pyshm_method`` (see there for locking, timeouts, errors).

                Args:
                    id (int): Label id 1..8.
                    text (str): Label text.

                Returns:
                    object: gxsm4 return value (usually None or a status), None on a PySHM error code.
                """
                return self.exec_pyshm_method ('set_sc_label', (id, text,))


        #################################################
        
        # convenience functions
        def set_current_level_zcontrol (self):
                """Set the Z-servo current level to the current setpoint.

                Reads 'dsp-fbs-mx0-current-set' and writes it to 'dsp-fbs-mx0-current-level'
                (two PySHM calls; changes the feedback configuration).

                Returns:
                    object: Return value of ``set()``.
                """
                return self.set('dsp-fbs-mx0-current-level', self.get('dsp-fbs-mx0-current-set'))
                    
        def set_current_level_0 (self):
                """Set the Z-servo current level 'dsp-fbs-mx0-current-level' to 0.

                One PySHM ``set`` call; changes the feedback configuration.

                Returns:
                    object: Return value of ``set()``.
                """
                return self.set('dsp-fbs-mx0-current-level', 0)

        

        ########### RPSPMC ONLY
        # Read complete RPSPMC HwI Monitoring Block
        def read_status(self):
                """Read the complete RPSPMC monitor SHM block into ``XYZ_monitor`` and ``rpspmc``.

                Read-only access to the "gxsm4rpspmc_monitors" SHM (101 float64 values),
                no PySHM call and no signal to gxsm4. Fills XYZ monitor/max/min (V), bias
                [10] (V), current [19] (nA), GVP U [13], PAC ampl [44] and dfreq [43] (Hz),
                Z-servo [50..61], scan geometry [70..80] (RPSPMC units, V) and FPGA time
                [100] (s). If the block is not mapped, it tries to map it again.

                Returns:
                    None.
                """
                with self.mutex:
                 try:

                        ### NEW FAST SHM XYZ.. postions:
                        #define VEC___T  0 // Sec FPGA
                        #define VEC___X  1 // 1,2: MAX, MIN peal readings, slow
                        #define VEC___Y  4 // 5,6: MAX, MIN
                        #define VEC___Z  7 // 8,9: MAX, MIN
                        #define VEC___U  10// Bias
                        #define VEC_IN1  11
                        #define VEC_IN2  12
                        #define VEC_IN3  13
                        #define VEC_IN4  14
                        #define VEC__AMPL 15
                        #define VEC__EXEC 16
                        #define VEC_DFREQ 17
                        #define VEC_PHASE 18
                        #define VEC______ 19
        
                        
                        # XYZ MAX MIN (3x3)
                        #memcpy  (shm_ptr, spmc_signals.xyz_meter, sizeof(spmc_signals.xyz_meter));
                        #           0,1,2,  3,4,5,  6,7,8,

                        # Monitors: Bias, reg, set,   GPVU,A,B,AM,FM, MUX, Signal (Current), AD463x[2], XYZ, XYZ0, XYZS
                        #           10,    11,  12,    13, 14,15,16,17, 18, 19,               20, 21,    22,  23,   24
                        #memcpy  (shm_ptr+sizeof(spmc_signals.xyz_meter), &spmc_parameters.bias_monitor, 21*sizeof(double));

                        # PAC-PLL Monitors: dc-offset, exec_ampl_mon, dds_freq_mon, dds_dfre, volume_mon, phase_mon, control_dfreq_mon
                        #memcpy  (shm_ptr+sizeof(spmc_signals.xyz_meter)+21*sizeof(double), &pacpll_parameters.dc_offset, 6*sizeof(double));
                        #                   40,        41,            42,           43,        44,          45,        46

                        # Z-Servo Info: mode, setpoint, cp, ci, cp_db, ci_db, upper, lower, setpoint_cz, level, in_offcomp, src_mux
                        #memcpy  (shm_ptr+50*sizeof(double), &spmc_parameters.z_servo_mode, 12*sizeof(double));

                        # Scan Info: alpha, slope-dzx,dzy,slew, scanpos-x,y,slew,opts, offset-x,y,z
                        #memcpy  (shm_ptr+70*sizeof(double), &spmc_parameters.alpha, 13*sizeof(double));

                        # FPGA RPSPMC uptime in sec, 8ns resolution -- i.e. exact time of last reading
                        #memcpy  (shm_ptr+100*sizeof(double), &spmc_parameters.uptime_seconds, sizeof(double));

                        gxsm_shares=np.ndarray((101), dtype=np.double, buffer=self.gxsm_shm.buf) # flat array all shares 
                        xyz=np.ndarray((9,), dtype=np.double, buffer=self.gxsm_shm.buf[8:],).reshape((3,3)).T  # X Mi Ma, Y Mi Ma, Z Mi Ma
                        self.XYZ_monitor['monitor']=xyz[0].copy().tolist()
                        self.XYZ_monitor['monitor_max']=xyz[1].copy().tolist()
                        self.XYZ_monitor['monitor_min']=xyz[2].copy().tolist()
                        self.debug_print (1, )
                        self.debug_print (1, 'rpspmc XYZ monitors:')
                        self.debug_print (1, self.XYZ_monitor)

                        self.rpspmc['bias']         = float(gxsm_shares[10])
                        self.rpspmc['current']      = float(gxsm_shares[19])
                        self.rpspmc['gvp']['u']     = float(gxsm_shares[13])
                        self.rpspmc['pac']['ampl']  = float(gxsm_shares[44])
                        self.rpspmc['pac']['dfreq'] = float(gxsm_shares[43])

                        self.rpspmc['zservo']['mode']        = gxsm_shares[50]
                        self.rpspmc['zservo']['setpoint']    = gxsm_shares[51]
                        self.rpspmc['zservo']['cp']          = gxsm_shares[52]
                        self.rpspmc['zservo']['ci']          = gxsm_shares[53]
                        self.rpspmc['zservo']['cp_db']       = gxsm_shares[54]
                        self.rpspmc['zservo']['ci_db']       = gxsm_shares[55]
                        self.rpspmc['zservo']['upper']       = gxsm_shares[56]
                        self.rpspmc['zservo']['lower']       = gxsm_shares[57]
                        self.rpspmc['zservo']['setpoint_cz'] = gxsm_shares[58]
                        self.rpspmc['zservo']['level']       = gxsm_shares[59]
                        self.rpspmc['zservo']['in_offcomp']  = gxsm_shares[60]
                        self.rpspmc['zservo']['src_mux']     = gxsm_shares[61]
                        
                        self.rpspmc['scan']['alpha']         = gxsm_shares[70]
                        self.rpspmc['scan']['slope']['dzx']  = gxsm_shares[71]
                        self.rpspmc['scan']['slope']['dzy']  = gxsm_shares[72]
                        self.rpspmc['scan']['slope']['slew'] = gxsm_shares[73]
                        self.rpspmc['scan']['x']             = gxsm_shares[74]
                        self.rpspmc['scan']['y']             = gxsm_shares[75]
                        self.rpspmc['scan']['slew']          = gxsm_shares[76]
                        self.rpspmc['scan']['opts']          = gxsm_shares[77]
                        self.rpspmc['scan']['offset']['x']   = gxsm_shares[78]
                        self.rpspmc['scan']['offset']['y']   = gxsm_shares[79]
                        self.rpspmc['scan']['offset']['z']   = gxsm_shares[80]
                        #self.rpspmc['scan']['offset']['xy_slew'] = gxsm_shares[81]
                        #self.rpspmc['scan']['offset']['z_slew']  = gxsm_shares[82]
                        
                        self.rpspmc['time']         = float(gxsm_shares[100])
                        self.debug_print (1, )
                        self.debug_print (1, 'All RPSPMC Control Monitors:')
                        self.debug_print (1, self.rpspmc)
                        self.debug_print (1, )
                        self.debug_print (1, "rpspmc['zservo'] Z-Servo Monitors:")
                        self.debug_print (1, self.rpspmc['zservo'])
                        self.debug_print (1, )
                        self.debug_print (1, "rpspmc['scan'] Scan Geom Monitors:")
                        self.debug_print (1, self.rpspmc['zservo'])
                        self.debug_print (1, )
                        
                 except AttributeError:
                        # just try open again
                        self.get_gxsm4rpspmc_shm_block()

        def rt_query_xyz(self):
                """Read the fast XYZ monitors from the RPSPMC monitor SHM block.

                Read-only SHM access under ``self.mutex``; no PySHM call. Re-maps the block if
                it is not mapped (then the previous values are returned).

                Returns:
                    dict: Keys monitor, monitor_max, monitor_min, each list[float] of length 3 = [X, Y, Z] in V
                    (HV monitor voltages).
                """
                with self.mutex:
                 try:
                        gxsm_shares=np.ndarray((101), dtype=np.double, buffer=self.gxsm_shm.buf) # flat array all shares 
                        xyz=np.ndarray((9,), dtype=np.double, buffer=self.gxsm_shm.buf[8:],).reshape((3,3)).T  # X Mi Ma, Y Mi Ma, Z Mi Ma
                        #xyz=np.ndarray((9,), dtype=np.double, buffer=self.gxsm_shm.buf).reshape((3,3)).T  # X Mi Ma, Y Mi Ma, Z Mi Ma
                        self.XYZ_monitor['monitor']=xyz[0].copy().tolist()
                        self.XYZ_monitor['monitor_max']=xyz[1].copy().tolist()
                        self.XYZ_monitor['monitor_min']=xyz[2].copy().tolist()

                 except AttributeError:
                        # just try open again
                        self.get_gxsm4rpspmc_shm_block()

                 return {
                        'monitor': list(self.XYZ_monitor['monitor']),
                        'monitor_max': list(self.XYZ_monitor['monitor_max']),
                        'monitor_min': list(self.XYZ_monitor['monitor_min']),
                 }

        def rt_query_rpspmc(self):
                """Read the fast RPSPMC controller monitors from the monitor SHM block.

                Read-only SHM access under ``self.mutex``; no PySHM call. Updates bias,
                current, GVP U, PAC ampl/dfreq, time, Z-servo and scan entries of
                ``self.rpspmc``. Re-maps the block if it is not mapped.

                Returns:
                    dict: Deep copy of ``self.rpspmc``: bias (float, V), current (float, nA), time (float, FPGA s),
                    gvp (dict x, y, z, u, a, b, am, fm), pac (dict incl. ampl, dfreq in Hz), zservo (dict mode,
                    setpoint, cp, ci, cp_db, ci_db, upper, lower, setpoint_cz, level, in_offcomp, src_mux) and
                    scan (dict alpha, slope{dzx, dzy, slew}, x, y, slew, opts, offset{x, y, z}; RPSPMC units, V).
                """
                with self.mutex:
                 try:
                        gxsm_shares=np.ndarray((101), dtype=np.double, buffer=self.gxsm_shm.buf) # flat array all shares 
                        self.rpspmc['bias']         = float(gxsm_shares[10])
                        self.rpspmc['current']      = float(gxsm_shares[19])
                        self.rpspmc['gvp']['u']     = float(gxsm_shares[13])
                        self.rpspmc['pac']['ampl']  = float(gxsm_shares[44])
                        self.rpspmc['pac']['dfreq'] = float(gxsm_shares[43])
                        self.rpspmc['time']         = float(gxsm_shares[100])
                        self.rpspmc['zservo']['mode']        = gxsm_shares[50]
                        self.rpspmc['zservo']['setpoint']    = gxsm_shares[51]
                        self.rpspmc['zservo']['cp']          = gxsm_shares[52]
                        self.rpspmc['zservo']['ci']          = gxsm_shares[53]
                        self.rpspmc['zservo']['cp_db']       = gxsm_shares[54]
                        self.rpspmc['zservo']['ci_db']       = gxsm_shares[55]
                        self.rpspmc['zservo']['upper']       = gxsm_shares[56]
                        self.rpspmc['zservo']['lower']       = gxsm_shares[57]
                        self.rpspmc['zservo']['setpoint_cz'] = gxsm_shares[58]
                        self.rpspmc['zservo']['level']       = gxsm_shares[59]
                        self.rpspmc['zservo']['in_offcomp']  = gxsm_shares[60]
                        self.rpspmc['zservo']['src_mux']     = gxsm_shares[61]
                        
                        self.rpspmc['scan']['alpha']         = gxsm_shares[70]
                        self.rpspmc['scan']['slope']['dzx']  = gxsm_shares[71]
                        self.rpspmc['scan']['slope']['dzy']  = gxsm_shares[72]
                        self.rpspmc['scan']['slope']['slew'] = gxsm_shares[73]
                        self.rpspmc['scan']['x']             = gxsm_shares[74]
                        self.rpspmc['scan']['y']             = gxsm_shares[75]
                        self.rpspmc['scan']['slew']          = gxsm_shares[76]
                        self.rpspmc['scan']['opts']          = gxsm_shares[77]
                        self.rpspmc['scan']['offset']['x']   = gxsm_shares[78]
                        self.rpspmc['scan']['offset']['y']   = gxsm_shares[79]
                        self.rpspmc['scan']['offset']['z']   = gxsm_shares[80]
                        #self.rpspmc['scan']['offset']['xy_slew'] = gxsm_shares[81]
                        #self.rpspmc['scan']['offset']['z_slew']  = gxsm_shares[82]
                        self.rpspmc['zservo']['setpoint']    = float(gxsm_shares[51])

                 except AttributeError:
                        # just try open again
                        self.get_gxsm4rpspmc_shm_block()

                 return copy.deepcopy(self.rpspmc)







                
