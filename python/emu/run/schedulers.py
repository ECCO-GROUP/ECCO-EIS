"""Schedulers: how the job steps of `emu run` (steps.py) are run.

- direct: now, in this process's terminal, in order, stopping at the
  first failure (JobFailed);
- the job as a bash script (job_script), which the PBS scheduler
  (later) writes with its #PBS lines and submits.
"""

import os
import subprocess

from . import steps as steps_mod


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
