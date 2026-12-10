#!/usr/bin/env python3
"""Fake samp.x for the tests: asks and writes like emu/samp.f (with the
adj_sub.f routines it calls), without the model grid or real numbers.

Usage as the real one: `samp.x <isamp> <source dir>` (1 = state, 2 =
control), answers on stdin, read like gfortran list-directed reads (blank
lines skipped, first item of a line taken; end of input or a bad number
is a runtime error, exit status 2). It reads `input_setup_dir` and needs
<dir>/emu_ref/XC.data; copies data.ecco_adj to data.ecco and edits it as
samp.x does; writes samp.info (with the source dir as given, e.g. the
literal "/inside_alt"), objf_mask_T, objf_<n>_mask_T (links), the masks
objf_<n>_mask_C, samp.dir_out, and creates emu_samp_<params>/temp.

Supported: 2-D state variables (SSH, OBP) and the controls, at a point
(native i,j or lon/lat) or from a user mask file (linked, as the real
one does). FAKE_SAMP_MASK_LINK=<name>: for a point, write the mask into
<name> and make objf_<n>_mask_C a symlink to it (as a user mask file is).

Run under the fake singularity, the container paths in input_setup_dir
(/emu_input_dir) and the current directory (/inside_out) are mapped with
FAKE_EMU_INPUT_DIR and FAKE_INSIDE_OUT.
"""

import datetime
import os
import re
import shutil
import struct
import sys

# Grid size of LLC90, as samp.f
NX, NY = 90, 1170
NMONTHS = 312

STATE_VARS = [("SSH", "(m)"), ("OBP", "(equivalent sea level m)"), ("THETA", "(deg C)"),
              ("SALT", "(PSU)"), ("UV", "(ij-velocity; m/s)")]
STATE_BARFILES = {1: "m_boxmean_eta_dyn", 2: "m_boxmean_obp"}
CTRL_VARS = [("empmr", "(upward kg/m^2/s)"), ("pload", "(downward N/m^2)"),
             ("qnet", "(upward W/m^2)"), ("qsw", "(upward W/m^2)"),
             ("saltflux", "(upward g/m^2/s)"), ("spflx", "(downard g/m^2/s)"),
             ("tauu", "(westward N/m^2)"), ("tauv", "(southward N/m^2)")]

# lon/lat answers with known grid points (example 1's), else a made-up point
KNOWN_POINTS = {(0.0, 90.0): (45, 585, 52.0, 89.7, 4204.2)}


def say(text=""):
    """Write one line to stdout at once (prompts appear in order)."""
    sys.stdout.write(text + "\n")
    sys.stdout.flush()


def runtime_error(message):
    """Stop as a gfortran runtime error does (status 2)."""
    sys.stdout.flush()
    sys.stderr.write("Fortran runtime error: " + message + "\n")
    sys.exit(2)


def read_line():
    """One input record; end of input is a runtime error."""
    line = sys.stdin.readline()
    if not line:
        runtime_error("End of file")
    return line.rstrip("\n")


def read_item(kind):
    """A list-directed read of one item: blank records are skipped and the
    first item (ended by a blank, comma or slash) is taken.
    """
    # Skip blank records, as gfortran's list-directed read does
    line = read_line()
    while not line.strip():
        line = read_line()
    item = re.split(r"[ ,/]+", line.strip())[0]
    # Convert as the Fortran variable's type would
    if kind == "char":
        return item[0]
    try:
        return int(item) if kind == "int" else float(item)
    except ValueError:
        runtime_error("Bad %s for item 1 in list input" % ("integer" if kind == "int" else "real"))


def sed_data_ecco(pattern, replacement):
    """Edit data.ecco as samp.x's `sed -i -e "s/.../.../g"` calls do."""
    with open("data.ecco") as f:
        text = f.read()
    with open("data.ecco", "w") as f:
        f.write(re.sub(pattern, replacement, text))


def duplicate_entries(old, new):
    """`sed -i -e "/(old)/{p;s|(old)|(new)|}" data.ecco`: each line with
    (old) is kept and followed by a copy with (new).
    """
    with open("data.ecco") as f:
        lines = f.read().splitlines(True)
    out = []
    for line in lines:
        if "(%s)" % old in line:
            out.append(line)
            line = line.replace("(%s)" % old, "(%s)" % new, 1)
        out.append(line)
    with open("data.ecco", "w") as f:
        f.writelines(out)


def write_mask(path, i, j):
    """A native 2-D big-endian real*4 mask, 1 at (i,j)."""
    values = [0.0] * (NX * NY)
    values[(j - 1) * NX + (i - 1)] = 1.0
    with open(path, "wb") as f:
        f.write(struct.pack(">%df" % len(values), *values))


def remove(path):
    """`rm -f` (also of a dangling link)."""
    if os.path.lexists(path):
        os.remove(path)


def select_point():
    """slct_2d_pt: native (i,j), or lon/lat; returns i, j, lon, lat."""
    say()
    say("Choose horizontal location ... ")
    say("   Enter 1 to select native grid location (i,j),  ")
    say("      or 9 to select by longitude/latitude ... (1 or 9)? ")
    iloc = read_item("int")
    if iloc != 9:
        # By native grid point, re-asked until in range
        say()
        say("   Identify point in native grid ... ")
        i = j = 0
        while i < 1 or i > NX:
            say("   i ... (1-%2d) ?" % NX)
            i = read_item("int")
        while j < 1 or j > NY:
            say("   j ... (1-%4d) ?" % NY)
            j = read_item("int")
        lon, lat, depth = float(i), float(j) / 10.0, 1000.0
    else:
        # By lon/lat: a known point, else a made-up wet one
        say()
        say("   Enter location's lon/lat (x,y) ... ")
        say("      longitude ... (E)?")
        x = read_item("real")
        say("      latitude ... (N)?")
        y = read_item("real")
        if (x, y) in KNOWN_POINTS:
            i, j, lon, lat, depth = KNOWN_POINTS[(x, y)]
        else:
            i = min(NX, 1 + int(x % 360.0) // 4)
            j = min(NY, max(1, 1 + int((y + 90.0) * (NY - 1) / 180.0)))
            lon, lat, depth = x, y, 1000.0
    # Confirm location
    say()
    say(" ...... Chosen point is (i,j) = %2d  %4d" % (i, j))
    say("         C-grid is (long E, lat N) = %6.1f %5.1f" % (lon, lat))
    say("         Depth (m)= %7.1f" % depth)
    say()
    return i, j, lon, lat


def define_variable(info, f1, barfile):
    """objf_var_2d / objf_ctrl_2d (then objf_var's time mask link and mask
    entry): returns the location string for the run directory's name.
    """
    sed_data_ecco(r"barfile\(%s\).*" % f1, "barfile(%s)='%s'" % (f1, barfile))
    # Type of spatial mask, re-asked until 1 or 2
    ifunc = 0
    while ifunc not in (1, 2):
        say("   Choose either VARIABLE at a point (1) or VARIABLE weighted in space (2) ... (1/2)?")
        ifunc = read_item("int")
    info.append("   ifunc = %2d" % ifunc)
    mask_c = "objf_%s_mask_C" % f1
    if ifunc == 1:
        # VARIABLE at a point
        say("   ... OBJF will be a scaled VARIABLE at a point")
        say()
        say("    i.e., MULT * VARIABLE ")
        info += ["   ... OBJF will be a scaled VARIABLE at a point", "",
                 "   i.e., MULT * VARIABLE ", ""]
        i, j, lon, lat = select_point()
        info += ["   pert_i, pert_j = %2d  %4d" % (i, j),
                 "    --> OBJF model grid location (i,j).", "",
                 "   long(E), lat(N) = %8.1f  %7.1f" % (lon, lat), ""]
        say("   Should value at point be relative to global mean ... (enter 1 for yes)?")
        iref = read_item("int")
        if iref == 1:
            say("   ... OBJF will be relative to global mean")
            say()
            info += ["   ... OBJF will be relative to global mean", ""]
        # The mask, or (FAKE_SAMP_MASK_LINK) a link to a mask file
        remove(mask_c)
        link = os.environ.get("FAKE_SAMP_MASK_LINK")
        if link:
            write_mask(link, i, j)
            os.symlink(link, mask_c)
        else:
            write_mask(mask_c, i, j)
        floc_loc = "%d_%d" % (i, j)
    else:
        # VARIABLE weighted in space: only a user mask file in the fake
        say("   ... OBJF will be a linear function of selected variable")
        say("    i.e., MULT * SUM( MASK * VARIABLE )")
        info += ["    --> OBJF is a linear function of selected variable(s)",
                 "    --> i.e., MULT * SUM( MASK * VARIABLE )", ""]
        say()
        say("   Interactively specify MASK (1) or read from user file (2) ... (1/2)?")
        if read_item("int") != 2:
            say("fake samp.x: interactive masks are not supported")
            sys.exit(3)
        say()
        say("    Reading MASK from user file.")
        info += ["    --> Reading MASK from user file.", ""]
        say()
        say("    !!!!! MASK file must exist (binary native format) before proceeding ... ")
        say()
        say("    Enter MASK filename (T in Eq 1 of Guide) ... ?")
        fmask = read_line().strip()
        info += ["", "   fmask = " + fmask, "    --> MASK file. ", ""]
        floc_loc = os.path.basename(fmask)
        remove(mask_c)
        os.symlink(fmask, mask_c)
    # Scaling factor
    say()
    say("   Enter scaling factor (alpha in Eq 1 of Guide)... ?")
    amult = read_item("real")
    say("   amult = %12.4E" % amult)
    info += ["   amult = %12.4E" % amult, "    --> OBJF Scaling factor. ", ""]
    fmult = ("%12.4E" % amult).ljust(24)
    sed_data_ecco(r"gencost\(%s\).*" % f1, "gencost(%s)= %s," % (f1, fmult))
    sed_data_ecco(r"is3d\(%s\).*" % f1, "is3d(%s)=.FALSE.," % f1)
    # objf_var: time mask link and the mask entry
    mask_t = "objf_%s_mask_T" % f1
    remove(mask_t)
    os.symlink("objf_mask_T", mask_t)
    sed_data_ecco(r"mask\(%s\).*" % f1, "mask(%s)='objf_%s_mask_'" % (f1, f1))
    return floc_loc


def main():
    # Arguments as samp.x: state (1) or control (2), and the source dir
    isamp = int(sys.argv[1])
    statedir = sys.argv[2]

    # input_setup_dir names the inputs; the grid must be there
    with open("input_setup_dir") as f:
        setup = f.readline().rstrip("\n")
    host_setup = setup
    if os.environ.get("FAKE_EMU_INPUT_DIR") and setup.startswith("/emu_input_dir"):
        host_setup = os.environ["FAKE_EMU_INPUT_DIR"] + setup[len("/emu_input_dir"):]
    grid = os.path.join(host_setup, "emu_ref", "XC.data")
    if not os.path.isfile(grid):
        say("  **** Error: model grid file = " + os.path.join(setup, "emu_ref", "XC.data"))
        say(" **** does not exist")
        sys.exit(0)  # a plain `stop`, as llc_sub.f's grid_info

    say()
    say("Evaluating model time-series ... ")
    say()
    say(" Define objective function (OBJF) ... ")

    # samp.info header and source, and data.ecco from data.ecco_adj
    info = ["***********************", "Output of samp.f",
            "Sampling Tool objective function (OBJF) specification",
            "***********************", ""]
    what = "Control" if isamp == 2 else "State"
    say(" %s will be sampled from : %s" % (what, statedir))
    info += ["", "%s sampled from   %s" % (what, statedir), ""]
    shutil.copyfile("data.ecco_adj", "data.ecco")

    if isamp != 2:
        # State: monthly or daily, re-asked until m/M/d/D
        say()
        say("Sampling State ..... ")
        fmd = "x"
        while fmd not in "mMdD":
            say()
            say("   Select Monthly or Daily mean ... (m/d)?")
            say("   (NOTE: daily mean available for SSH and OBP only.)")
            fmd = read_item("char")
            if fmd not in "mMdD":
                say("   Invalid choice ... ")
        say()
        say("   fmd = " + fmd)
        info += ["", "   fmd = " + fmd]
        if fmd in "dD":
            line, mvar, floc_time, period = "   ==> Sampling daily means ... ", 2, "d", "day"
        else:
            line, mvar, floc_time, period = "   ==> Sampling MONTHLY means ... ", 5, "m", "month"
        say(line)
        info.append(line)
        names = STATE_VARS
    else:
        # Control: weekly
        say()
        say("Sampling Control ..... ")
        say(" Available VARIABLES are ... ")
        for n, (name, unit) in enumerate(CTRL_VARS, 1):
            say("   %2d) %s %s" % (n, name, unit))
        say()
        say("   fmd = w")
        say("   ==> Sampling weekly means ... ")
        info += ["", "   fmd = w", "   ==> Sampling weekly means ... "]
        mvar, floc_time, period = 8, "w", "week"
        names = CTRL_VARS
    sed_data_ecco("OBJF_PRD", period)

    # The dummy temporal mask (uninitialized in samp.f; zeros here)
    remove("objf_mask_T")
    with open("objf_mask_T", "wb") as f:
        f.write(b"\0" * (4 * NMONTHS))

    if isamp != 2:
        say(" Available VARIABLES are ... ")
        for n, (name, unit) in enumerate(names[:mvar], 1):
            say("   %2d) %s %s" % (n, name, unit))

    # Loop over OBJF variables until one outside 1..mvar
    nobjf = 0
    iobjf = 1
    floc_var = floc_loc = ""
    while 1 <= iobjf <= mvar:
        say()
        say("------------------")
        say("   Choose OBFJ variable (v in Eq 1 of Guide) # %d ... (1-%d)?" % (nobjf + 1, mvar))
        say("   (Enter 0 to end variable selection)")
        iobjf = read_item("int")
        if 1 <= iobjf <= mvar:
            nobjf += 1
            name, unit = names[iobjf - 1]
            say("   OBJF variable %2d is %s" % (nobjf, name))
            info += ["", "------------------", "OBJF variable # %2d" % nobjf,
                     "   iobjf = %2d" % iobjf, "    --> OBJF variable : %s %s" % (name, unit), ""]
            if nobjf != 1:
                duplicate_entries(nobjf - 1, nobjf)
            else:
                floc_var = str(iobjf)
            if isamp != 2 and iobjf not in STATE_BARFILES:
                say("fake samp.x: only SSH and OBP are supported")
                sys.exit(3)
            barfile = STATE_BARFILES[iobjf] if isamp != 2 else "dummy_" + name
            loc = define_variable(info, str(nobjf), barfile)
            if nobjf == 1:
                floc_loc = loc
        elif nobjf == 0:
            say(" Invalid selection ... ")
            say(" No variable selected ... TERMINATING")
            sys.stderr.write("STOP 1\n")
            sys.exit(1)
    with open("samp.info", "w") as f:
        f.write("\n".join(info) + "\n")

    # The run directory: emu_samp_<time>_<var>_<loc>_<n>, renamed if it exists
    dir_out = "emu_samp_%s_%s_%s_%d" % (floc_time, floc_var, floc_loc, nobjf)
    say()
    say("Sampling Tool output will be in : " + dir_out)
    say()
    if os.path.exists(dir_out):
        say(" **** WARNING: Directory exists already : " + dir_out)
        dir_out += datetime.datetime.now().strftime("_%Y%m%d_%H%M%S")
        say()
        say("**** Renaming output directory to :" + dir_out)
        say()
    os.mkdir(dir_out)
    os.mkdir(os.path.join(dir_out, "temp"))
    # getcwd as the container sees it: /inside_out for the bound directory
    cwd = os.getcwd()
    inside_out = os.environ.get("FAKE_INSIDE_OUT")
    if inside_out and os.path.realpath(inside_out) == os.path.realpath(cwd):
        cwd = "/inside_out"
    with open("samp.dir_out", "w") as f:
        f.write("%s\n%s/%s/temp\n%s/output\n" % (dir_out, cwd, dir_out, dir_out))
    say("... Done samp setup of data.ecco")
    say()


main()
