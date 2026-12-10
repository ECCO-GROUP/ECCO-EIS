"""Schedulers: how the job steps of `emu run` (steps.py) are run.

- direct: now, in this process's terminal, in order, stopping at the
  first failure (JobFailed);
- pbs: the job as a plain bash script (job_script; no Python on the
  compute node) in <run dir>/temp/pbs_<tool>.sh, with the #PBS lines
  (shell, walltime, output to the run dir, then the site's and the
  user's own lines); its last step moves the script to output/ (as
  1.2a's pbs_*.sh do); submitted with qsub, or the command printed
  (no submit).
"""

import os
import shlex
import shutil
import subprocess

from emu.inputs.submit import SubmitError, submit as qsub_submit
from emu.settings import WALLTIME, pbs_directives

from . import steps as steps_mod

# The walltime when neither the user, their settings nor the site give one
DEFAULT_WALLTIME = "01:00:00"


class SchedulerError(Exception):
    """The job can't be written or submitted; the message says why."""


class JobFailed(Exception):
    """A job step failed: names the step and its exit status."""

    def __init__(self, step, status):
        super().__init__(f"step {step} failed (exit status {status})")
        self.step = step
        self.status = status


def job_script(steps, runner, job_dir, header_lines=()):
    """A bash job script running the (resolved) job steps: #!/bin/bash,
    any header lines (e.g. #PBS lines), then render_steps.
    """
    # The #! line, the scheduler's lines, then the steps
    head = ["#!/bin/bash"] + list(header_lines)
    return "\n".join(head) + "\n\n" + steps_mod.render_steps(steps, runner, job_dir)


class DirectScheduler:
    """Runs the job steps now, in the job directory."""

    name = "direct"

    def __init__(self, runner):
        self.runner = runner

    def _run_part(self, part, job_dir):
        """Run one part from job_dir; its exit status."""
        # A container run through the runner, stdin at end of file
        if isinstance(part, steps_mod.Container):
            return self.runner.run(part.image, part.commands, job_dir, alt=part.alt, stdin=[])
        # Shell lines in their own bash, stopping at the first failure
        return subprocess.run(["bash", "-c", "set -e\n" + part.text], cwd=job_dir,
                              stdin=subprocess.DEVNULL).returncode

    def run(self, steps, job_dir):
        """Run the (resolved) job steps in order from job_dir; JobFailed
        at the first part that fails (nothing after it runs).
        """
        job_dir = os.path.abspath(job_dir)
        # Each step's parts in order; stop at the first failure
        for step in steps:
            for part in step.parts:
                status = self._run_part(part, job_dir)
                if status != 0:
                    raise JobFailed(step.name, status)


def check_walltime(value, where):
    """value if it is HH:MM:SS; else SchedulerError naming where it came from."""
    if not (isinstance(value, str) and WALLTIME.match(value)):
        raise SchedulerError(f"{where}: the walltime must be HH:MM:SS, not {value!r}")
    return value


def choose_walltime(walltime, site, personal, default=DEFAULT_WALLTIME):
    """The job's walltime: the given one (--walltime), else the user's
    (pbs.walltime in ~/.emu/settings.json), else the site's, else default.
    """
    # The first one given, checked
    if walltime:
        return check_walltime(walltime, "--walltime")
    mine = personal.get("pbs", {}).get("walltime")
    if mine:
        return check_walltime(mine, "pbs.walltime in ~/.emu/settings.json")
    if site is not None and site.walltime:
        return site.walltime
    return default


class PbsScheduler:
    """Writes the job steps as a PBS job script in the job directory
    (<run dir>/temp) and submits it with qsub (or prints the command).
    """

    name = "pbs"

    def __init__(self, runner, tool, site=None, personal=None, walltime=None,
                 submit=True, default_walltime=DEFAULT_WALLTIME, out=print,
                 run=subprocess.run, which=shutil.which, directives=()):
        self.runner = runner
        self.tool = tool
        self.site = site
        self.personal = personal or {}
        # The user's lines for this job only (--pbs-directive), after the saved ones
        self.directives = list(directives)
        # The walltime is checked now, before anything runs
        self.walltime = choose_walltime(walltime, site, self.personal, default_walltime)
        self.submit = submit
        self.out = out
        self._run = run
        self._which = which

    def script_path(self, job_dir):
        """Where the job script goes: <job dir>/pbs_<tool>.sh."""
        return os.path.join(os.path.abspath(job_dir), f"pbs_{self.tool}.sh")

    def header_lines(self, run_dir):
        """The script's lines before the steps: the #PBS lines, then umask."""
        # 1.2a's fixed lines (bash, joined output), with the output to the run dir
        lines = ["#PBS -S /bin/bash",
                 f"#PBS -l walltime={self.walltime}",
                 "#PBS -j oe",
                 f"#PBS -o {run_dir}/"]
        # The site's lines, then the user's own (saved, then this job's), each once
        own = pbs_directives(self.site, self.personal)
        own += [line for line in self.directives if line not in own]
        lines += ["#PBS " + line for line in own]
        # Files the job writes readable by all, as 1.2a's scripts
        return lines + ["", "umask 022"]

    def check(self, cwd):
        """What can be checked before the run starts: PBS can't write the
        job output to a run dir (under cwd) with spaces, and submitting
        needs qsub on this host. SchedulerError if either fails.
        """
        # The run dir is made in cwd, so a space in cwd is one in the run dir
        if any(c.isspace() for c in cwd):
            raise SchedulerError(f"PBS can't write job output to a run directory in {cwd!r} "
                                 "(it has spaces); run in another directory")
        # qsub, unless only the script is written
        if self.submit and self._which("qsub") is None:
            raise SchedulerError("qsub was not found on this host; run where it is, or "
                                 "write the job script only with --no-submit")

    def script_text(self, steps, job_dir):
        """The job script: the header, the steps, then a last step moving
        the script to <run dir>/output/.
        """
        job_dir = os.path.abspath(job_dir)
        run_dir = os.path.dirname(job_dir)
        # PBS can't take an output path with spaces
        if any(c.isspace() for c in run_dir):
            raise SchedulerError(f"PBS can't write job output to {run_dir!r} (it has spaces); "
                                 "run in another directory")
        # The script itself ends in output/, as in 1.2a (the trailing / makes
        # mv fail rather than rename it if output/ is missing)
        script = self.script_path(job_dir)
        last = steps_mod.JobStep("move the job script", [steps_mod.Shell(
            "mv " + shlex.quote(script) + " " + shlex.quote(os.path.join(run_dir, "output")) + "/")])
        return job_script(list(steps) + [last], self.runner, job_dir,
                          self.header_lines(run_dir))

    def write(self, steps, job_dir):
        """Write the job script (runnable) into job_dir; its path."""
        path = self.script_path(job_dir)
        text = self.script_text(steps, job_dir)
        # A new file only: an earlier job's script is not overwritten
        try:
            with open(path, "x") as f:
                f.write(text)
            os.chmod(path, 0o755)
        except OSError as error:
            raise SchedulerError(f"Can't write the job script {path}: "
                                 f"{error.strerror}") from None
        return path

    def run(self, steps, job_dir):
        """Write the job script for the (resolved) job steps and submit
        it; the job ID, or None when not submitting (the command printed).
        """
        path = self.write(steps, job_dir)
        self.out(f"Wrote the job script {path}")
        # Not submitting: say how to
        if not self.submit:
            self.out(f"To submit it: qsub {shlex.quote(path)}")
            return None
        # qsub from the script's directory; a failure names the script
        try:
            job_id = qsub_submit(path, run=self._run, which=self._which)
        except SubmitError as error:
            raise SchedulerError(f"{error} (the job script is {path})") from None
        self.out(f"Submitted the job {job_id}")
        return job_id
