#!/bin/bash
#=================================
# Check a built EMU image:
#
#   check_images.sh tools  emu-tools-<version>.sif
#   check_images.sh mitgcm emu-mitgcm-v4r4-<version>.sif
#
# - every program EMU expects is there (analysis programs, or MITgcm for
#   each nproc and hello.x), and its libraries resolve;
# - the commands the scripts run inside the image exist;
# - no TAF output (ad_taf_output.f, ad_input_code.f, nproc.tar,
#   /opt/nproc) is anywhere in the image;
# - /ecco/emu is empty (the host's EMU directory is bound there);
# - the labels say what the image is.
# Exit status: 0 all checks passed, 1 a check failed, 2 usage.
#=================================

set -u

kind=${1:-}
image=${2:-}
if [[ $kind != tools && $kind != mitgcm ]] || [[ ! -f $image ]]; then
    echo "usage: check_images.sh tools|mitgcm IMAGE.sif" >&2
    exit 2
fi

failed=0
fail() { echo "FAILED: $*"; failed=1; }

#---------------------------------
# What this kind of image must hold
nprocs="13 36 48 68 72 96 192 360"
if [[ $kind == tools ]]; then
    programs=""
    for x in samp do_samp fgrd_spec fgrd_pert fgrd adj conv do_conv trc budg do_budg \
             do_budg_flx_combine msim_ave6hrly msim_avefiles msim_ic set_samp do_atrb \
             mask check_timing; do
        programs="$programs /ecco/exe/$x.x"
    done
    commands="bash sed find cp ln python3 parallel"
else
    programs="/opt/hello.x"
    for n in $nprocs; do
        for x in v4r4_flx v4r4_flx_ad trc trc_ad; do
            programs="$programs /ecco/exe/nproc/$n/$x.x"
        done
    done
    commands="bash sed find cp ln python3 mpirun"
fi

#---------------------------------
# Run one shell command inside the image
in_image() {
    singularity exec "$image" sh -c "$1" 2>/dev/null
}

#---------------------------------
# Programs present, and their libraries resolve
echo "Checking $kind image $image"
for prog in $programs; do
    if ! in_image "test -f $prog"; then
        fail "missing: $prog"
        continue
    fi
    missing_lib=$(in_image "ldd $prog" | grep "not found" | head -1)
    [[ -z $missing_lib ]] || fail "library not found for $prog: $missing_lib"
done

#---------------------------------
# Commands the scripts run inside the image
for c in $commands; do
    in_image "command -v $c > /dev/null" || fail "command not found in the image: $c"
done

#---------------------------------
# No TAF output anywhere in the image
taf=$(in_image "find / -xdev \( -name ad_taf_output.f -o -name ad_input_code.f \
                  -o -name nproc.tar -o -path /opt/nproc \) -print 2>/dev/null | head -5")
if [[ -n $taf ]]; then
    fail "TAF output in the image: $(echo $taf)"
fi

#---------------------------------
# /ecco/emu is an empty mount point
if [[ -n $(in_image "ls -A /ecco/emu 2>/dev/null") ]]; then
    fail "/ecco/emu is not empty (it must be a bare mount point for the host's EMU directory)"
fi

#---------------------------------
# Labels
labels=$(singularity inspect --labels "$image" 2>/dev/null)
label() { echo "$labels" | sed -n "s/^$1: //p"; }
[[ $(label org.ecco.emu.image) == "$kind" ]] || \
    fail "label org.ecco.emu.image is '$(label org.ecco.emu.image)', not '$kind'"
[[ $(label org.ecco.emu.release) == v4r4-llc90-flux ]] || \
    fail "label org.ecco.emu.release is '$(label org.ecco.emu.release)'"
[[ -n $(label org.ecco.emu.version) ]] || fail "label org.ecco.emu.version is missing"
if [[ $kind == mitgcm ]]; then
    [[ $(label org.ecco.emu.config) == "${EMU_CONFIG_COMMIT:-f1815e0}" ]] || \
        fail "label org.ecco.emu.config is '$(label org.ecco.emu.config)', not '${EMU_CONFIG_COMMIT:-f1815e0}'"
fi

#---------------------------------
if [[ $failed -eq 0 ]]; then
    echo "All checks passed ($(echo $programs | wc -w) programs; version $(label org.ecco.emu.version))"
fi
exit $failed
