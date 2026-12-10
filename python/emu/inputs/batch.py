"""PBS job scripts for `emu inputs fetch`.

render_pbs writes a job that runs the given `emu inputs fetch` command
with a --time-limit below the walltime, so the job ends on its own terms
and can simply be submitted again to carry on. The credentials are not
in the script: `emu` reads ~/.emu_cred itself.

At NAS, compute nodes have no internet access, so the job only holds a
connection and runs the fetch on a front end (`front_end`, e.g. pfe)
over ssh. NAS's balancer behind `ssh pfe` has handed out front ends that
compute nodes can't reach (2026-11-29, retired pfe23/24/26/27 still in
/etc/ballastrc), so the job tries the balancer's choice, then each host
listed for the alias in /etc/ballastrc in random order, connecting
directly, and uses the first that answers.
"""

import re
import shlex

BALLASTRC = "/etc/ballastrc"
SSH_BALANCE = "/usr/local/bin/ssh-balance"
JOB_NAME = "emu_fetch"

# HH:MM:SS; \Z, not $, so a trailing newline is not accepted
_WALLTIME = re.compile(r"^(\d+):(\d\d):(\d\d)\Z")


def walltime_seconds(walltime):
    """Seconds in an HH:MM:SS walltime; ValueError otherwise."""
    match = _WALLTIME.match(walltime)
    if not match:
        raise ValueError(f"walltime must be HH:MM:SS, not {walltime!r}")
    hours, minutes, seconds = (int(g) for g in match.groups())
    return (hours * 60 + minutes) * 60 + seconds


def time_limit_for(walltime):
    """The --time-limit for a job: 30 minutes below the walltime (half
    the walltime for jobs under an hour), as `<N>m` or `<N>s`.
    """
    total = walltime_seconds(walltime)
    limit = total - min(30 * 60, total // 2)
    return f"{limit // 60}m" if limit % 60 == 0 else f"{limit}s"


def render_pbs(emu, fetch_args, directives, walltime, output_dir, front_end=None,
               script_path=None, ballastrc=BALLASTRC, ssh_balance=SSH_BALANCE):
    """The text of a PBS job running `emu fetch_args... --time-limit L`.

    emu:        path of the install's emu command
    fetch_args: the arguments after `emu` (inputs fetch --dir ... ...)
    directives: #PBS lines (system then personal), without "#PBS"
    walltime:   HH:MM:SS
    output_dir: where PBS writes the job's output (-o)
    front_end:  host alias to run the fetch on over ssh (None: run here)
    script_path: where the script will be saved, for its submit hint

    ValueError if output_dir has white space (PBS -o can't take it).
    """
    if any(c.isspace() for c in output_dir):
        raise ValueError(f"PBS can't write job output to a path with spaces: {output_dir!r}")
    limit = time_limit_for(walltime)
    command = " ".join(shlex.quote(a) for a in [emu] + list(fetch_args) + ["--time-limit", limit])
    pbs = ["-S /bin/bash", f"-N {JOB_NAME}", "-j oe", f"-o {output_dir.rstrip('/')}/",
           f"-l walltime={walltime}"] + list(directives)

    lines = ["#!/bin/bash"] + [f"#PBS {d}" for d in pbs] + ["", f"""\
#=================================
# EMU input download as a batch job (written by `emu inputs fetch`).
# Submit it with:  qsub {shlex.quote(script_path) if script_path else "<this file>"}
# It downloads for at most {limit} (below the walltime) and then stops
# cleanly; if the download isn't finished, submit it again: it carries on
# where it stopped. Credentials: emu reads ~/.emu_cred (mode 600).
#=================================

umask 022
fetch=({command})
echo "emu_fetch job: started $(date) on $(hostname)"
"""]

    # Run the fetch here, or on the first reachable front end
    if front_end is None:
        lines.append("""\
#=================================
# Run the fetch on this node
"${fetch[@]}"
status=$?
""")
    else:
        lines.append(f"""\
#=================================
# Choose a front end this node can reach: the balancer's choice, then the
# hosts listed for the alias in {ballastrc} (random order), each
# reached directly rather than through the balancer
front_end={shlex.quote(front_end)}
ssh_opts="-o BatchMode=yes -o ProxyCommand=none -o ConnectTimeout=20"
listed=$(sed -n "s/^hosts_$front_end[[:space:]]\\{{1,\\}}//p" {shlex.quote(ballastrc)} 2> /dev/null)
candidates="$({shlex.quote(ssh_balance)} -l "$front_end" 2> /dev/null) $(shuf -e $listed)"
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
    echo "emu_fetch job: cannot reach $h"
done
if [[ -z $host ]]; then
    echo "emu_fetch job: no front end for '$front_end' could be reached" \\
         "(tried:${{tried:- none}}). QUITTING."
    exit 2
fi
echo "emu_fetch job: fetching on $host"

#=================================
# Run the fetch on that front end (the command quoted for the remote shell)
ssh -n $ssh_opts "$host" "$(printf '%q ' "${{fetch[@]}}")"
status=$?
""")

    lines.append("""\
#=================================
# Report how it ended
echo "emu_fetch job: ended $(date) with exit status $status"
case $status in
    0) echo "All files in place." ;;
    1) echo "Not finished (stopped at the time limit, or some files failed)." \\
            "Submit the job again with qsub to continue." ;;
    *) echo "Could not run the fetch; see the messages above." ;;
esac
exit $status
""")
    return "\n".join(lines)
