#!/usr/bin/env python3
"""Fake do_samp.x for the tests: reads and writes like emu/do_samp.f
(with emu_sub.f's chk_mask2d and samp_2d_*_wgtd), with made-up numbers.

Usage as the real one: `do_samp.x <source dir>`. It reads data.ecco's
&ECCO_GENCOST_NML (avgperiod, barfile, mask), checks each
<mask>C file (must exist and be a native 2-D real*4 field, else "STOP 1"),
lists <source dir>/<file>*.data into samp.dum_data (as `ls` does, with
the source dir as given, e.g. /inside_alt/...), and writes samp.out_<n>
(n real*4 values and their mean, big-endian), samp.step_<n> (the time
steps from the file names, int32 big-endian) and samp.txt.

Under the fake singularity, a source dir starting with /inside_alt is
read from FAKE_INSIDE_ALT on the host.
"""

import os
import re
import struct
import sys

# Grid size of LLC90, as do_samp.f
NX, NY = 90, 1170

# State and control files by period and barfile
STATE_FILES = {"month": "state_2d_set1_mon", "day": "state_2d_set1_day"}
CONTROL_FILES = {"dummy_" + n: n + "_weekly_v1"
                 for n in ("empmr", "pload", "qnet", "qsw", "saltflux", "spflx", "tauu", "tauv")}


def say(text=""):
    """Write one line to stdout at once."""
    sys.stdout.write(text + "\n")
    sys.stdout.flush()


def stop(status):
    """A Fortran `stop <status>`."""
    sys.stdout.flush()
    sys.stderr.write("STOP %d\n" % status)
    sys.exit(status)


def gencost():
    """The (index → {key: value}) entries of data.ecco's gencost namelist."""
    entries = {}
    with open("data.ecco") as f:
        text = f.read()
    for key, index, value in re.findall(r"(\w+)\((\d+)\)\s*=\s*([^\n]*)", text):
        entries.setdefault(int(index), {})[key] = value.strip().rstrip(",").strip().strip("'")
    return entries


def check_mask(name):
    """chk_mask2d: the mask must exist with the native 2-D size."""
    if not os.path.exists(name):
        say(" File does not exist ... " + name)
        say(" ... aborting")
        stop(1)
    if os.path.getsize(name) != NX * NY * 4:
        say(" File size %d" % (NX * NY * 4))
        say(" does not match native grid")
        say(" Is input mask on native 2D grid?")
        say(" ... aborting")
        stop(1)
    with open(name, "rb") as f:
        values = struct.unpack(">%df" % (NX * NY), f.read())
    # Report the largest value and its (i,j), and the sum, as chk_mask2d
    k = max(range(len(values)), key=lambda n: abs(values[n]))
    say()
    say("   Mask file : " + name)
    say("   Masks maximum absolute value = %12.4E" % values[k])
    say("         at (i,j) =%5d %5d" % (k % NX + 1, k // NX + 1))
    say("   Masks sum = %12.4E" % sum(values))


def main():
    # The source dir as given, and where it is on the host
    statedir = sys.argv[1]
    say(" inputdir read : " + statedir)
    host_dir = statedir
    if os.environ.get("FAKE_INSIDE_ALT") and statedir.startswith("/inside_alt"):
        host_dir = os.environ["FAKE_INSIDE_ALT"] + statedir[len("/inside_alt"):]

    # The OBJF terms samp.x set up
    entries = gencost()
    terms = [entries[n] for n in sorted(entries) if entries[n].get("gencost_name") == "boxmean"]
    say(" nobjf = %12d" % len(terms))
    period = terms[0].get("gencost_avgperiod", "")
    if period == "month":
        say("Sampling MONTHLY means ... ")
    elif period == "day":
        say("Sampling DAILY means ... ")
    elif period == "week":
        say("Sampling weekly control ... ")
    else:
        say(" This should not happen ... ")
        say(" avgperiod = " + period)
        sys.exit(0)
    say()

    # Each term: its mask, then the files it samples (listed in samp.dum_data)
    for term in terms:
        check_mask(term["gencost_mask"] + "C")
        if period == "week":
            ffile = CONTROL_FILES[term["gencost_barfile"]]
        else:
            ffile = STATE_FILES[period]
        names = sorted(n for n in os.listdir(host_dir)
                       if n.startswith(ffile) and n.endswith(".data")) if os.path.isdir(host_dir) else []
        with open("samp.dum_data", "w") as f:
            f.writelines(os.path.join(statedir, n) + "\n" for n in names)
        if not names:
            # The real one reads past an empty list: no records
            sys.stderr.write("Fortran runtime error: no records\n")
            sys.exit(2)
        steps = [int(n[len(ffile) + 1:-len(".data")]) for n in names]

    # Made-up samples (anomalies about their mean) and the outputs
    nrec = len(steps)
    objf = [0.001 * n for n in range(nrec)]
    mean = sum(objf) / nrec
    objf = [v - mean for v in objf]
    mobjf = 1.0 + mean
    with open("samp.out_%d" % nrec, "wb") as f:
        f.write(struct.pack(">%df" % nrec, *objf) + struct.pack(">f", mobjf))
    with open("samp.step_%d" % nrec, "wb") as f:
        f.write(struct.pack(">%di" % nrec, *steps))
    with open("samp.txt", "w") as f:
        f.write("%10s   %20s\n" % ("time(hr)", "sample"))
        for step, value in zip(steps, objf):
            f.write("%10d   %20.12E\n" % (step, value + mobjf))


main()
