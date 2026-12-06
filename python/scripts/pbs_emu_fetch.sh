#PBS -S /bin/bash
#PBS -l select=1:ncpus=40:model=cas_ait
#PBS -l walltime=24:00:00
#PBS -j oe
#PBS -o ./
#PBS -m bea
#PBS -N emu_fetch

umask 022

#=================================
# PBS script to download EMU input files at NAS with `emu inputs fetch`.
# The fetch runs on a front end (pfe) through emu_fetch_pfe.sh, since
# NAS compute nodes have no internet access; this job only holds the
# connection. If the job ends before the download is complete, submit
# it again: it carries on where it stopped.
#
# Edit the settings below, then submit with "qsub pbs_emu_fetch.sh".
#=================================

#=================================
# Settings
emu_repo=/nobackup/$USER/ECCO-EIS                # ECCO-EIS checkout
emu_input_dir=/nobackup/$USER/emu_input_dir      # where the inputs go
fetch_args="--all"                               # or e.g. "--tools samp,budg"
limit=1410m                                      # below the walltime above (one number
                                                 # and unit s/m/h/d: 1410m = 23.5 h)
front_end=pfe                                    # NAS front-end alias to fetch on

echo "pbs_emu_fetch.sh: started $(date)"

#=================================
# Choose a front end this compute node can reach. "ssh pfe" goes through
# NAS's balancer (ssh-balance), which can pick a front end that compute
# nodes cannot resolve or reach (pfe27 on 2026-11-29). So take the
# balancer's choice first, then the other front ends listed for the
# alias in /etc/ballastrc in random order, and connect to them directly.
ssh_opts="-o BatchMode=yes -o ProxyCommand=none -o ConnectTimeout=20"
listed=$(sed -n "s/^hosts_$front_end[[:space:]]\{1,\}//p" /etc/ballastrc 2> /dev/null)
candidates="$(/usr/local/bin/ssh-balance -l "$front_end" 2> /dev/null) $(shuf -e $listed)"
host=
tried=
for h in $candidates; do
    # skip hosts already tried (the balancer's choice is also in the list)
    [[ " $tried " == *" $h "* ]] && continue
    tried="$tried $h"
    if ssh -n $ssh_opts "$h" true > /dev/null 2>&1; then
        host=$h
        break
    fi
    echo "pbs_emu_fetch.sh: cannot reach $h"
done
if [[ -z $host ]]; then
    echo "pbs_emu_fetch.sh: no front end for '$front_end' could be reached" \
         "(tried:${tried:- none}). QUITTING."
    exit 2
fi
echo "pbs_emu_fetch.sh: fetching on $host"

#=================================
# Run the fetch on that front end and report how it ended
ssh -n $ssh_opts "$host" "$emu_repo/python/scripts/emu_fetch_pfe.sh" "$limit" \
    --dir "$emu_input_dir" $fetch_args
status=$?
echo "pbs_emu_fetch.sh: ended $(date) with exit status $status"
case $status in
    0) echo "All files in place." ;;
    1) echo "Not finished (stopped at the time limit, or some files failed)." \
            "See $emu_input_dir/fetch_failures.txt if present, and submit again." ;;
    *) echo "Could not run the fetch; see the messages above." ;;
esac
exit $status
