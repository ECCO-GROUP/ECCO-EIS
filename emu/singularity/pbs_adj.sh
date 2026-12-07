#PBS -S /bin/bash 
#CHOOSE_NODES
#PBS -l walltime=WHOURS_EMU:00:00
#PBS -j oe
#PBS -o ./
#PBS -m bea
#CHOOSE_DEVEL

#=================================
# Shell script for V4r4 Adjoint Tool (singularity)
#=================================

#=================================
# Set program specific parameters 
nprocs=EMU_NPROC
emu_input_dir=EMU_INPUT_DIR
mitgcm_image=MITGCM_IMAGE
emu_bind="EMU_BIND"
native_mpiexec=NATIVE_MPIEXEC

rundir=YOURDIR

#=================================
# cd to directory to run rundir
cd ${rundir}
 
echo 'Running MITgcm_ad (v4r4_flx_ad.x) ... '

# ================================
# build Singularity script 
/bin/rm -f my_commands.sh 
echo '#!/bin/bash -e' > my_commands.sh && chmod +x my_commands.sh
echo 'cd /inside_out' >> my_commands.sh
echo "ln -sf \${emu_exe:-\${emu_dir}/emu/exe}/nproc/${nprocs}/v4r4_flx_ad.x . "  >> my_commands.sh
echo "ln -sf \${emu_dir}/emu/emu_input/nproc/${nprocs}/data.exch2 . "        >> my_commands.sh

singularity exec ${emu_bind} --bind ${emu_input_dir}:/emu_input_dir:ro --bind ${PWD}:/inside_out \
     ${mitgcm_image} /inside_out/my_commands.sh

/bin/rm -f my_commands.sh
echo '#!/bin/bash -e' > my_commands.sh && chmod +x my_commands.sh
echo 'cd /inside_out' >> my_commands.sh
echo './v4r4_flx_ad.x'     >> my_commands.sh

# ---------------------------
echo 'before v4r4_flx_ad.x'
date
# Capture the start time
start_time=$(date +%s)
# ---------------------------

${native_mpiexec} -np ${nprocs}  --use-hwthread-cpus \
    singularity exec ${emu_bind} --bind ${emu_input_dir}:/emu_input_dir:ro \
    --bind ${rundir}:/inside_out ${mitgcm_image} /inside_out/my_commands.sh

echo 'Sucessfully ran MITgcm_ad (v4r4_flx_ad.x) ... '

# ---------------------------
echo 'after v4r4_flx_ad.x'
date
# Capture the end time
end_time=$(date +%s)
# Calculate the duration
duration=$((end_time - start_time))

# Convert the duration to hours, minutes, and seconds
hours=$((duration / 3600))
minutes=$(( (duration % 3600) / 60 ))
seconds=$((duration % 60))

# Print the duration in hour:minute:second format
printf "Time taken (hh:mm:ss): %d:%02d:%02d\n" $hours $minutes $seconds
# ---------------------------

#=================================
# Save adjoint gradients 

adoutdir=../output
mkdir ${adoutdir}

# adjoint gradient with respect to atmospheric controls 
mv adxx_empmr.0*.* ${adoutdir}
mv adxx_pload.0*.* ${adoutdir}
mv adxx_qnet.0*.* ${adoutdir}
mv adxx_qsw.0*.* ${adoutdir}
mv adxx_saltflux.0*.* ${adoutdir}
mv adxx_spflx.0*.* ${adoutdir}
mv adxx_tauu.0*.* ${adoutdir}
mv adxx_tauv.0*.* ${adoutdir}

# adjoint gradient with respect to initial condition 
mv adxx_etan.0*.* ${adoutdir}
mv adxx_theta.0*.* ${adoutdir}
mv adxx_salt.0*.* ${adoutdir}
mv adxx_uvel.0*.* ${adoutdir}
mv adxx_vvel.0*.* ${adoutdir}

# adjoint gradient with respect to mixing parameters 
mv adxx_diffkr.0*.* ${adoutdir}
mv adxx_kapgm.0*.* ${adoutdir}
mv adxx_kapredi.0*.* ${adoutdir}

mv data.ecco ${adoutdir}
mv data ${adoutdir}
mv adj.info ${adoutdir}

# master STDOUT & STDERR 
mv STDOUT.0000 ${adoutdir}
mv STDERR.0000 ${adoutdir}

# Save mask
PUBLICDIR/misc_move_files.sh ./ ${adoutdir} '*mask_C'
PUBLICDIR/misc_move_files.sh ./ ${adoutdir} '*mask_S'
PUBLICDIR/misc_move_files.sh ./ ${adoutdir} '*mask_W'
PUBLICDIR/misc_move_files.sh ./ ${adoutdir} '*mask_T'

#=================================
# Delete tape files

/bin/rm -f tapes/tapes*

