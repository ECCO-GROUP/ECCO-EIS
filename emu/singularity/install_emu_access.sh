#!/bin/bash -e 
#
# Install shell scripts to run EMU
#

umask 022

echo ""
echo "Installing EMU scripts for running EMU Tools (singularity) ... "

# ----------------------------------------
# Choose and create destination directory 
echo 
echo "Enter destination directory name ... ?"
read useraccessdir

echo 
echo "EMU Scripts destination will be "${useraccessdir}
if [ ! -d ${useraccessdir} ]; then
    mkdir ${useraccessdir}
fi

# Make sure path is absolute
useraccessdir=$(realpath "$useraccessdir")

# ----------------------------------------
# ID path to EMU Singularity image (sif file).

# ..................
# Look for sif in default location

echo 
echo "Enter full path to EMU singularity image ... ?"
read singularity_image

# check file
if [ ! -e "${singularity_image}" ] || [ ! -x "${singularity_image}" ]; then
    echo 
    echo "Singularity Image File does not exist or is not executable."
    exit 1 
fi    

# Make sure path is absolute
singularity_image=$(realpath "$singularity_image")
emu_dir=$(dirname "$singularity_image")

# An image labelled as EMU's MITgcm image means the split images
# (MITgcm + tools); emu.sif has no such label and is used as before
image_kind=$(singularity inspect --labels "${singularity_image}" 2>/dev/null \
                 | sed -n 's/^org.ecco.emu.image: //p')
if [[ ${image_kind} == tools ]]; then
    echo
    echo "${singularity_image} is the EMU tools image; enter the EMU MITgcm image first."
    exit 1
fi

if [[ ${image_kind} == mitgcm ]]; then
    mitgcm_image=${singularity_image}
    echo
    echo "EMU MITgcm image: ${mitgcm_image}"

    # The tools image
    echo
    echo "Enter full path to the EMU tools image ... ?"
    read tools_image
    if [ ! -e "${tools_image}" ] || [ ! -x "${tools_image}" ]; then
        echo
        echo "Singularity Image File does not exist or is not executable."
        exit 1
    fi
    tools_image=$(realpath "$tools_image")
    tools_kind=$(singularity inspect --labels "${tools_image}" 2>/dev/null \
                     | sed -n 's/^org.ecco.emu.image: //p')
    if [[ ${tools_kind} != tools ]]; then
        echo
        echo "${tools_image} is not an EMU tools image."
        exit 1
    fi
    echo "EMU tools image: ${tools_image}"

    # The EMU directory (scripts and namelists), bound into the containers
    echo
    echo "Enter the EMU directory (the directory containing emu/, e.g. from git archive) ... ?"
    read emu_dir
    if [ ! -d "${emu_dir}/emu/singularity" ]; then
        echo
        echo "${emu_dir} has no emu/singularity: not an EMU directory."
        exit 1
    fi
    emu_dir=$(realpath "$emu_dir")
    # The directory goes into --bind options and sed replacements
    if [[ ${emu_dir} == *[[:space:]\|\&\#:]* ]]; then
        echo
        echo "${emu_dir}: the EMU directory's path must not contain spaces or the characters | & # :"
        exit 1
    fi
    echo "EMU directory: ${emu_dir}"

    # One settings form per install: rewrite the file
    echo 'mitgcm_'${mitgcm_image}   > ${useraccessdir}/install_emu_access.singularity
    echo 'tools_'${tools_image}    >> ${useraccessdir}/install_emu_access.singularity
    echo 'emudir_'${emu_dir}       >> ${useraccessdir}/install_emu_access.singularity
else
    echo 'image_'${singularity_image}   > ${useraccessdir}/install_emu_access.singularity

    echo 
    echo "EMU singularity image: ${singularity_image}"
fi

# ----------------------------------------
# Installing scripts from EMU source files 

currentdir=$PWD
cd ${useraccessdir}

cp -p ${emu_dir}/emu/emu*.sh .
cp -p ${emu_dir}/emu/pbs*.sh .
cp -p ${emu_dir}/emu/README*  .
cp -p ${emu_dir}/emu/Guide*.pdf .
cp -p ${emu_dir}/emu/misc*.sh .
cp -p ${emu_dir}/emu/misc*.txt .
emu_version="singularity" 
cp -p -f ${emu_dir}/emu/${emu_version}/emu_* .
cp -p -f ${emu_dir}/emu/${emu_version}/pbs_* .
cp -p -f ${emu_dir}/emu/${emu_version}/misc_* .
cp -p -f ${emu_dir}/emu/${emu_version}/README* .

ln -sf ${useraccessdir}/emu.sh ${useraccessdir}/emu

# copy emu_plot
cp -p -f -r ${emu_dir}/emu/emu_plot/* .

# ----------------------------------------
# Setup emu environment variables

./emu_env.sh

cd ${currentdir}

# ----------------------------------------
# Finish 

echo 
echo 
echo "install_emu_access.sh (singularity) execution complete. $(date)"
echo 
echo 
