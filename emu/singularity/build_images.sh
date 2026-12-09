#!/bin/bash
#=================================
# Build an EMU Singularity image from a committed version of ECCO-EIS.
#
#   build_images.sh tools  --out DIR
#   build_images.sh mitgcm --out DIR --nproc-tar PATH
#
#   tools    emu-tools-<version>.sif         EMU's Fortran analysis programs
#   mitgcm   emu-mitgcm-v4r4-<version>.sif   OpenMPI + MITgcm for each nproc
#
# The source is `git archive HEAD` of this checkout (uncommitted changes
# are refused, so the version names the code). The MITgcm image compiles
# its adjoint from TAF output in nproc.tar; TAF is not run. nproc.tar is
# only read: the build removes it from the image, the scratch directory
# is removed even if the build fails, and lines quoting TAF output are
# removed from the kept log.
#
# Builds use `singularity build --fakeroot`, which needs the scratch
# directory on local disk (EMU_BUILD_SCRATCH, default /var/tmp).
# Environment: EMU_CONFIG_COMMIT (default f1815e0) for the MITgcm image.
#=================================

set -u
umask 022

usage() {
    echo "usage: build_images.sh tools|mitgcm --out DIR [--nproc-tar PATH]" >&2
    exit 2
}

#---------------------------------
# Options
image=${1:-}
[[ $image == tools || $image == mitgcm ]] || usage
shift
out=
nproc_tar=
while [ $# -gt 0 ]; do
    case "$1" in
        --out) out=${2:-}; shift 2 ;;
        --nproc-tar) nproc_tar=${2:-}; shift 2 ;;
        *) usage ;;
    esac
done
[[ -n $out ]] || usage
if [[ $image == mitgcm ]]; then
    if [[ -z $nproc_tar || ! -r $nproc_tar ]]; then
        echo "build_images.sh: the MITgcm image needs --nproc-tar PATH (TAF output)" >&2
        exit 2
    fi
    nproc_tar=$(readlink -f "$nproc_tar")
fi
config_commit=${EMU_CONFIG_COMMIT:-f1815e0}

#---------------------------------
# The source: a committed version of this checkout
here=$(cd "$(dirname "$0")" && pwd)
repo=$(git -C "$here" rev-parse --show-toplevel) || exit 2
if [[ -n $(git -C "$repo" status --porcelain --untracked-files=no) ]]; then
    echo "build_images.sh: $repo has uncommitted changes; commit them first" >&2
    exit 2
fi
version=$(git -C "$repo" describe --tags --always)

#---------------------------------
# Output names (never overwrite an image)
mkdir -p "$out" || exit 2
out=$(readlink -f "$out")
if [[ $image == tools ]]; then
    sif=$out/emu-tools-${version}.sif
    def=$repo/emu/singularity/sif_tools.def
else
    sif=$out/emu-mitgcm-v4r4-${version}.sif
    def=$repo/emu/singularity/sif_mitgcm.def
fi
if [[ -e $sif ]]; then
    echo "build_images.sh: $sif already exists; remove it or commit a new version" >&2
    exit 2
fi
log=$out/build_${image}_$(date +%Y%m%d-%H%M).log

#---------------------------------
# Scratch on local disk, removed on any exit
scratch_root=${EMU_BUILD_SCRATCH:-/var/tmp}
fstype=$(stat -f -c %T "$scratch_root" 2>/dev/null)
if [[ $fstype == nfs* || $fstype == lustre || $fstype == autofs || $fstype == gpfs || $fstype == fuseblk || $fstype == cifs || $fstype == smb* ]]; then
    echo "build_images.sh: scratch $scratch_root is on $fstype; fakeroot builds need local disk (set EMU_BUILD_SCRATCH)" >&2
    exit 2
fi
# Earlier builds' scratch left behind (killed builds skip the cleanup)
for stale in "$scratch_root"/emu_build.*; do
    [[ -d $stale && -O $stale ]] && \
        echo "build_images.sh: WARNING: $stale is left from an earlier build and may hold TAF output; remove it" >&2
done
scratch=$(mktemp -d "$scratch_root/emu_build.XXXXXX") || exit 2
cleanup() {
    # The scratch holds the image's root filesystem (with the TAF output
    # during a MITgcm build) and the full log: remove all of it, and say
    # so loudly if that wasn't possible
    ${EMU_BUILD_CHMOD:-chmod} -R u+w "$scratch" 2>/dev/null
    rm -rf "$scratch" 2>/dev/null
    if [[ -e $scratch ]]; then
        echo "build_images.sh: WARNING: scratch $scratch could not be removed;" \
             "it may hold TAF output: remove it (e.g. with singularity cache clean or" \
             "the system administrator)" >&2
    fi
}
trap cleanup EXIT
mkdir -p "$scratch/tmp" "$scratch/cache"
export SINGULARITY_TMPDIR=$scratch/tmp SINGULARITY_CACHEDIR=$scratch/cache

#---------------------------------
# The source archive
git -C "$repo" archive --format=tar -o "$scratch/emu_src.tar" HEAD || exit 2

#---------------------------------
# Build (full log in scratch)
args=(build --fakeroot --build-arg "emu_src=$scratch/emu_src.tar"
      --build-arg "emu_version=$version")
if [[ $image == mitgcm ]]; then
    args+=(--build-arg "nproc_tar=$nproc_tar"
           --build-arg "config_commit=$config_commit"
           --build-arg "taf_md5=$(md5sum "$nproc_tar" | cut -d' ' -f1)")
fi
echo "Building $sif from $def (EMU $version); log: $log"
singularity "${args[@]}" "$scratch/image.sif" "$def" > "$scratch/build.log" 2>&1
status=$?

#---------------------------------
# Keep the log without lines quoting TAF output: a gfortran message
# about ad_taf_output.f is its location line, then blank, source
# (" 1234 | ...") and marker ("      |   1") lines, with "......" between
# excerpts, ending with the Warning:/Error: line; drop that whole block
# (lines that only name the files, e.g. make commands, stay). Fail safe:
# if a TAF block ends on
# a line of an unknown kind, a source excerpt after it may still be TAF
# source, so it is counted as suspect and the log is not kept.
awk '
    function excerpt(line) { return line ~ /^[[:space:]]*[0-9]*[[:space:]]*\|/ }
    in_block && (/^[[:space:]]*$/ || excerpt($0) || /^\.\.\.\.\.\.$/) { dropped++; next }
    in_block && /^(Warning|Error|Fatal Error):/ { in_block = 0; dropped++; next }
    in_block { in_block = 0; after_taf = 1 }
    /(ad_taf_output|ad_input_code)\.f:[0-9]+(:[0-9]+)?:/ { in_block = 1; after_taf = 0; dropped++; next }
    after_taf && excerpt($0) { suspect++; next }
    after_taf && (/^[^[:space:]]+:[0-9]+:[0-9]+:$/ || /^(Warning|Error|Fatal Error):/) { after_taf = 0 }
    { print }
    END {
        printf "[build_images.sh: %d lines from TAF output removed]\n", dropped
        if (suspect) printf "[build_images.sh: %d SUSPECT lines]\n", suspect
    }
' "$scratch/build.log" > "$log"
if grep -q "SUSPECT lines\]$" "$log"; then
    rm -f "$log"
    echo "build_images.sh: the build log may still quote TAF output after filtering;" \
         "it was not kept (look at the full log in scratch before this script exits)" >&2
    exit 1
fi

if [[ $status -ne 0 ]]; then
    echo "build_images.sh: the build failed (exit $status); see $log" >&2
    exit 1
fi
mv "$scratch/image.sif" "$sif"
chmod 755 "$sif"
echo "Built $sif"
