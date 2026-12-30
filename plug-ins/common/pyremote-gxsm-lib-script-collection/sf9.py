# GVP "default": fill in the one-row VSet program that removes a left over GVP offset in U (bias) and Z.
# RPSPMC only. Copy to ~/.gxsm4/pyaction/ to run it with Shift-F9 in a scan window.
#
# It only fills in rows 00 and 01 of the GVP table. Check the row, then press Execute on the GVP tab.
# These two rows are overwritten: STO your program first, or name a memo slot in STORE_TO.
# The options A, B, R, FS, RF and VX have no remote id. If they are checked in row 00, uncheck them by hand.

STORE_TO = None   # memo slot for the present program, for example "VPJ". The slot is overwritten!
Z_SPEED  = 2.0    # A/s, speed for removing the Z offset
MIN_TIME = 1.0    # s

def gvp_default():
    if int(gxsm.rtquery("s")[2]) == 1:
        print("GVP default: a scan or GVP is running, nothing changed.")
        return

    bias     = float(gxsm.get("dsp-fbs-bias"))            # set bias
    u_offset = float(gxsm.get("dsp-GVP-U-MONITOR")) - bias  # the U reading includes the set bias
    z_offset = float(gxsm.get("dsp-GVP-ZS-MONITOR"))
    if not (abs(bias) <= 10 and abs(u_offset) <= 20 and abs(z_offset) < 1e5):
        print("GVP default: no valid readings, nothing changed.")
        return

    if STORE_TO:
        gxsm.action("DSP_VP_STO_" + STORE_TO)

    gxsm.set("dsp-gvp-n01",  "0")    # row 01 is the end of the program
    gxsm.set("dsp-gvp-dt01", "0")

    # check VSet again to get the default marks: X, Y = X (no change), all others = Set
    gxsm.action("UNCHECK-dsp-gvp-VS00")
    gxsm.action("CHECK-dsp-gvp-VS00")
    gxsm.action("CHECK-dsp-gvp-FB00")

    for c in ("dx", "dy", "dz", "da", "db", "dam", "dfm", "nrep", "pcjr"):
        gxsm.set("dsp-gvp-" + c + "00", "0")
    gxsm.set("dsp-gvp-du00", "%.6f" % bias)
    gxsm.set("dsp-gvp-dt00", "%.2f" % max(MIN_TIME, abs(z_offset) / Z_SPEED))
    gxsm.set("dsp-gvp-n00",  "2")

    print("GVP default: offset U = %.4f V, Z = %.3f A. Row 00 is ready, check it and press Execute." % (u_offset, z_offset))

gvp_default()
