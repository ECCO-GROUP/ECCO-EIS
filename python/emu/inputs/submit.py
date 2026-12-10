"""Running `emu inputs fetch` as a batch job: the guided questions, the
job script file and its submission with qsub.

The job script comes from emu.inputs.batch. Its #PBS lines are the
site's (from `emu setup`) followed by the user's own (e.g.
-W group_list=...), which are kept in ~/.emu/settings.json when the
user agrees. The script and the job's output go in <input dir>/batch/
by default, not the user's home directory. The job reads the
credentials from ~/.emu_cred, so it needs that file.
"""

import os
import shlex
import shutil
import subprocess
import time

from emu.inputs.batch import render_pbs, time_limit_for, walltime_seconds
from emu.settings import load_personal, pbs_directives, save_personal

BATCH_DIR = "batch"
DEFAULT_WALLTIME = "24:00:00"


class SubmitError(Exception):
    """The job can't be written or submitted; the message says why."""


def default_script_path(root, now=None):
    """<input dir>/batch/emu_fetch_<yyyymmdd-HHMM>.pbs"""
    stamp = time.strftime("%Y%m%d-%H%M", time.localtime(now))
    return os.path.join(root, BATCH_DIR, f"emu_fetch_{stamp}.pbs")


def emu_command():
    """The emu command the job runs: the install's bin/emu (EMU_HOME)."""
    home = os.environ.get("EMU_HOME")
    if home:
        return os.path.join(home, "bin", "emu")
    raise SubmitError("a batch job needs an EMU install (made with `emu setup`), so the job "
                      "can run its bin/emu; this emu is a development checkout")


def ask_personal_lines(ask, out, site, personal):
    """Show the site's and the saved personal #PBS lines, ask for more;
    return (extra lines, save?).
    """
    out("#PBS lines for this job:")
    for line in site.directives:
        out(f"  #PBS {line}    (site setting)")
    saved = personal.get("pbs", {}).get("directives", [])
    for line in saved:
        out(f"  #PBS {line}    (your setting, from ~/.emu/settings.json)")
    out("Add your own lines, e.g. -W group_list=g12345 at NAS (Enter when done).")
    extra = []
    while True:
        line = ask("#PBS line > ").strip()
        if not line:
            break
        extra.append(line[len("#PBS"):].strip() if line.startswith("#PBS") else line)
    save = False
    if extra:
        answer = ask("Save these lines in ~/.emu/settings.json for your later jobs? "
                     "[Y/n] > ").strip().lower()
        save = answer in ("", "y", "yes")
    return extra, save


def keep_personal_lines(extra, save, personal, out=print):
    """Check the user's extra #PBS lines (one line each) and, when save,
    add them to ~/.emu/settings.json; return the personal settings (as
    saved, if they were).
    """
    # Each must be a single line, or it would break the script
    for line in extra:
        if "\n" in line or "\r" in line:
            raise SubmitError(f"a #PBS line must be one line: {line!r}")
    # Saved after the user's earlier lines, each once
    if save and extra:
        saved = personal.get("pbs", {}).get("directives", [])
        merged = saved + [line for line in extra if line not in saved]
        try:
            save_personal({"pbs": dict(personal.get("pbs", {}), directives=merged)})
        except OSError as error:
            raise SubmitError(f"Can't save ~/.emu/settings.json: {error.strerror}") from None
        personal = load_personal()
        out("Saved in ~/.emu/settings.json.")
    return personal


def ask_walltime(ask, out, default):
    """The job's walltime, HH:MM:SS."""
    while True:
        answer = ask(f"Walltime for the job (HH:MM:SS) [{default}] > ").strip() or default
        try:
            walltime_seconds(answer)
            return answer
        except ValueError:
            out("  Please give hours:minutes:seconds, e.g. 24:00:00.")


def ask_script_path(ask, out, default):
    """Where to write the job script (its directory gets the job output)."""
    while True:
        answer = ask(f"Write the job script to [{default}] > ").strip() or default
        path = os.path.abspath(os.path.expanduser(answer))
        if any(c.isspace() for c in os.path.dirname(path)):
            out("  PBS can't write job output to a directory with spaces; choose another.")
            continue
        return path


def write_script(path, text):
    """Write the job script (readable by all, runnable), creating its directory."""
    if os.path.exists(path):
        raise SubmitError(f"{path} already exists; choose another name")
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "x") as f:
            f.write(text)
        os.chmod(path, 0o755)
    except OSError as error:
        raise SubmitError(f"Can't write {path}: {error.strerror}") from None


def submit(path, run=subprocess.run, which=shutil.which):
    """qsub the script from its directory; return the job ID."""
    if which("qsub") is None:
        raise SubmitError("qsub was not found on this host; submit the job from one where "
                          f"it is: qsub {path}")
    result = run(["qsub", path], capture_output=True, text=True, cwd=os.path.dirname(path))
    if result.returncode != 0:
        message = (result.stderr or result.stdout).strip() or f"exit status {result.returncode}"
        raise SubmitError(f"qsub failed: {message}")
    return result.stdout.strip()


def prepare_job(args, fetch_args, root, site, guided, ask=None, out=print, cred_ok=True):
    """Build the job: ask (guided) or take from options the personal
    lines, walltime and script path; write the script; return its path
    and whether to submit it.
    """
    ask = ask or (lambda prompt: input(prompt))
    personal = load_personal()

    # Personal #PBS lines: saved ones plus any new (asked, or --pbs-directive)
    if guided:
        if site.front_end:
            out("Note: the job does no downloading itself; it holds a connection while the "
                f"download runs on a front end ({site.front_end}). A whole node is charged "
                "for the job's run time; a screen session on the front end costs nothing.")
        extra, save = ask_personal_lines(ask, out, site, personal)
    else:
        extra, save = list(args.pbs_directive or []), args.save_settings
    personal = keep_personal_lines(extra, save, personal, out)
    lines = pbs_directives(site, personal)
    lines += [line for line in extra if line not in lines]

    # Walltime and the time limit below it
    default_walltime = site.walltime or DEFAULT_WALLTIME
    if args.walltime:
        walltime = args.walltime
        walltime_seconds(walltime)
    elif guided:
        walltime = ask_walltime(ask, out, default_walltime)
    else:
        walltime = default_walltime
    if guided:
        out(f"The download stops cleanly after {time_limit_for(walltime)}, before the "
            "walltime; submit the job again to continue.")

    # The script's path, then the script
    path = args.script or default_script_path(root)
    if guided and not args.script:
        path = ask_script_path(ask, out, path)
    path = os.path.abspath(path)
    text = render_pbs(emu_command(), fetch_args, lines, walltime, os.path.dirname(path),
                      front_end=site.front_end, script_path=path)
    write_script(path, text)

    # Show what differs from job to job (the full script is in the file)
    out(f"\nWrote the job script {path}")
    for line in [f"-l walltime={walltime}"] + lines:
        out(f"  #PBS {line}")
    where = (f"on a front end ({site.front_end})" if site.front_end
             else "on the compute node")
    out(f"  runs {where}: {shlex.join(['emu'] + list(fetch_args) + ['--time-limit', time_limit_for(walltime)])}")
    out(f"(To see the whole script: cat {shlex.quote(path)})\n")

    # Submit now?
    if not cred_ok:
        out("The job needs ~/.emu_cred for the credentials; create it, then submit with:\n"
            f"  qsub {path}")
        return path, False
    if args.submit is not None:
        return path, args.submit
    if guided:
        answer = ask("Submit it now with qsub? [Y/n] > ").strip().lower()
        return path, answer in ("", "y", "yes")
    return path, False
