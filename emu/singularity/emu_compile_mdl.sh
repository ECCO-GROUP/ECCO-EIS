#!/bin/bash -e 

# Enable command printing
set -x 

#
umask 022

#====================================
# Compile models employed by EMU for select nproc 
#====================================

echo " "
echo "Compiling MITgcm for EMU (singularity) ... "
echo " "

# ----------------------------------------
# Options (all optional; without them the script works as before):
#   --src DIR        EMU source tree (DIR/emu/emu_input/nproc/<N>/SIZE.h);
#                    default: the tree this script is in
#   --build DIR      where MITgcm is downloaded and compiled; default: <src>/WORKDIR
#   --out DIR        where executables go (DIR/<nproc>/); default: <src>/emu/exe/nproc
#   --no-copy-input  don't copy namelist, namelist_offline_ptracer, scripts
#                    into <src> (step 6)
# Environment: EMU_CONFIG_COMMIT, the ECCO-v4-Configurations commit to
# build (default f1815e0, the flux-forced code emu.sif was built from);
# EMU_TAF_DIR, where <nproc>/ad_taf_output.f is (default /opt/nproc).
src_dir=
build_dir=
out_dir_nproc=
copy_input=1
while [ $# -gt 0 ]; do
    case "$1" in
        --src) src_dir=$2; shift 2 ;;
        --build) build_dir=$2; shift 2 ;;
        --out) out_dir_nproc=$2; shift 2 ;;
        --no-copy-input) copy_input=0; shift ;;
        *) echo "emu_compile_mdl.sh: unknown option $1" >&2; exit 2 ;;
    esac
done
config_commit=${EMU_CONFIG_COMMIT:-f1815e0}
taf_dir=${EMU_TAF_DIR:-/opt/nproc}

# ----------------------------------------
# ID path to EMU tools

# Get the full path name of this script (located in emu/singularity) 
script_path=$(readlink -f "$0")

# Get the directory containing the script (full path to emu/singularity)
singularity_dir=$(dirname "$script_path")

# Get the parent directory of emudir (full path to parent directory of emu)
emu_dir=$(dirname "$(dirname "$singularity_dir")")
if [ -n "$src_dir" ]; then
    emu_dir=$(readlink -f "$src_dir")
fi
build_dir=${build_dir:-${emu_dir}/WORKDIR}
out_dir_nproc=${out_dir_nproc:-${emu_dir}/emu/exe/nproc}

cd $emu_dir

# ----------------------------------------
# Specify nproc
echo "Choose number of CPU cores (nproc) to use for MITgcm employed by EMU." 
echo "Choose among the following nproc ... "
echo " "
echo "   13"
echo "   36"
echo "   48"
echo "   68"
echo "   72"
echo "   96"
echo "  192"
echo "  360"
echo " "
echo "Enter choice for nproc ... ?"

read emu_nproc

if [ "$emu_nproc" -ne  13 ] && \
   [ "$emu_nproc" -ne  36 ] && \
   [ "$emu_nproc" -ne  48 ] && \
   [ "$emu_nproc" -ne  68 ] && \
   [ "$emu_nproc" -ne  72 ] && \
   [ "$emu_nproc" -ne  96 ] && \
   [ "$emu_nproc" -ne 192 ] && \
   [ "$emu_nproc" -ne 360 ]; then 
    echo "Invalid choice for nproc ... " $emu_nproc
    exit 1 
else
    echo "nproc will be ... " $emu_nproc
    echo " "
fi

# Make directory for executables
exedir=${out_dir_nproc}/${emu_nproc}
if [ ! -d "$exedir" ]; then
    mkdir -p $exedir
fi
exedir=$(readlink -f "$exedir")

# 0) Test if the build directory already exists. If so, skip downloading.
new_compilation=1
if [ ! -d "$build_dir" ]; then
    new_compilation=0

# 1) Make temporary directory for code download and compilation
    mkdir -p "$build_dir"
    cd "$build_dir"

# 2) Download MITgcm "checkpoint  66g".
    echo " " 
    echo "Downloading MITgcm -------------------------------------------------------"
    echo " "
    git clone https://github.com/MITgcm/MITgcm.git -b checkpoint66g

# 3) Create and cd to subdirectory V4r4
    cd MITgcm
    mkdir -p V4r4
    cd V4r4

# 4) Download V4 configurations, at the pinned commit (an unpinned
#    clone may not match the TAF output or earlier builds)
    git clone https://github.com/ECCO-GROUP/ECCO-v4-Configurations
    if ! git -C ECCO-v4-Configurations checkout -q "$config_commit"; then
        echo "emu_compile_mdl.sh: ECCO-v4-Configurations has no commit $config_commit" >&2
        exit 1
    fi
    git -C ECCO-v4-Configurations rev-parse --short=7 HEAD > "$build_dir/CONFIG_COMMIT"

# 5) Extract flux-forced configuration of the model.
    mv ECCO-v4-Configurations/ECCOv4\ Release\ 4/flux-forced .
    rm -rf ECCO-v4-Configurations
    cd flux-forced

# 6) Copy to emu_dir flux-forced directories with files needed for emu
    if [ $copy_input -eq 1 ]; then
        cp -rf namelist ${emu_dir}
        cp -rf namelist_offline_ptracer ${emu_dir}
        cp -rf scripts ${emu_dir}
    fi

# End step 0) 
else
    cd "$build_dir"/MITgcm/V4r4/flux-forced
fi 

# Record the model source used, next to the executables (the commit
# recorded when the configuration was cloned; "unknown" for an older build tree)
if [ -f "$build_dir/CONFIG_COMMIT" ]; then
    used_commit=$(cat "$build_dir/CONFIG_COMMIT")
else
    used_commit=unknown
fi
echo "MITgcm checkpoint66g" > ${exedir}/BUILD_SOURCES
echo "ECCO-v4-Configurations ${used_commit}" >> ${exedir}/BUILD_SOURCES

# 7) Set MPI_INC_DIR for MITgcm compilation 
export MPI_INC_DIR='/opt/ompi/include'

# 8) Compile off-line passive tracer version of MITgcm (generates
#    executable "mitgcmuv" in directory build_trc)
echo " " 
echo "COMPILING offline tracer model -------------------------------------------"
echo " "
if [ $new_compilation -eq 0 ]; then 
    mkdir build_trc
    cd build_trc
    ../../../tools/genmake2 -mods=../code_offline_ptracer -optfile=../../../tools/build_options/linux_amd64_gfortran -mpi
    sed -i '/^FFLAGS/s/$/ -fallow-argument-mismatch/' Makefile
    make depend
else
    cd build_trc
    make clean
fi 
/bin/cp -f ../code_offline_ptracer/OFFLINE_OPTIONS.h.fwd ../code_offline_ptracer/OFFLINE_OPTIONS.h 
/bin/rm SIZE.h
ln -sf ${emu_dir}/emu/emu_input/nproc/${emu_nproc}/SIZE.h .
make all
cp mitgcmuv ${exedir}/trc.x
cd ..

# 9) Compile off-line adjoint passive tracer version of MITgcm
#    (generates executable "mitgcmuv" in directory build_trc_adj)
echo " " 
echo "COMPILING offline tracer model ADJOINT -----------------------------------"
echo " "
if [ $new_compilation -eq 0 ]; then 
    mkdir build_trc_ad
    cd build_trc_ad
    ../../../tools/genmake2 -mods=../code_offline_ptracer -optfile=../../../tools/build_options/linux_amd64_gfortran -mpi
    sed -i '/^FFLAGS/s/$/ -fallow-argument-mismatch/' Makefile
    make depend
else
    cd build_trc_ad
    make clean
fi
/bin/cp -f ../code_offline_ptracer/OFFLINE_OPTIONS.h.adj ../code_offline_ptracer/OFFLINE_OPTIONS.h 
/bin/rm SIZE.h
ln -sf ${emu_dir}/emu/emu_input/nproc/${emu_nproc}/SIZE.h .
make all
cp mitgcmuv ${exedir}/trc_ad.x
cd ..

# 10) Compile MITgcm program (generates executable "mitgcmuv").
echo " " 
echo "COMPILING V4r4 ------------------------------------------------------------"
echo " "
if [ $new_compilation -eq 0 ]; then 
    mkdir build
    cd build
    ../../../tools/genmake2 -mods=../code -optfile=../../../tools/build_options/linux_amd64_gfortran -mpi
    sed -i '/^FFLAGS/s/$/ -fallow-argument-mismatch/' Makefile
    make depend
else
    cd build
    make clean
fi 
/bin/rm SIZE.h
ln -sf ${emu_dir}/emu/emu_input/nproc/${emu_nproc}/SIZE.h .
make all
cp mitgcmuv ${exedir}/v4r4_flx.x
cd ..

# 11) Derive adjoint of MITgcm by TAF and compile (generates executable
#    "mitgcmuv_ad"). This step compiles the TAF generated adjoint code 
#    ad_taf_output.f generated elsewhere (Copied into directory /opt/nproc)
#    rather than calling TAF from this script. 

echo " " 
echo "COMPILING V4r4 ADJOINT ----------------------------------------------------"
echo " "
if [ $new_compilation -eq 0 ]; then 
    mkdir build_ad
    cd build_ad
    ../../../tools/genmake2 -mods=../code -optfile=../../../tools/build_options/linux_amd64_gfortran -mpi
    sed -i '/^FFLAGS/s/$/ -fallow-argument-mismatch/' Makefile
    make depend
else
    cd build_ad
    make clean
fi 
/bin/rm SIZE.h
ln -sf ${emu_dir}/emu/emu_input/nproc/${emu_nproc}/SIZE.h .
make ad_input_code.f
cp ${taf_dir}/${emu_nproc}/ad_taf_output.f .
ls -al
make adall
cp mitgcmuv_ad ${exedir}/v4r4_flx_ad.x
cd ..
#
#
