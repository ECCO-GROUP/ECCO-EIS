"""Steps: a tool of `emu run` is an ordered list of steps, each either

- Here(name, func): Python run on the host, before the job (prompts,
  small files, a program fed the answers); func(context) is called;
- JobStep(name, parts, mode): part of the job, a list of
  - Container(image, commands, alt): bash commands run in an image by
    the runner (its command line, as a job script holds it), with the
    job directory bound at /inside_out (and alt at /inside_alt);
  - Shell(text): plain bash lines run on the host in the job directory
    (mv, sed, mkdir, the moves helper's snippet).
  A JobStep's parts may also be a callable taking the context, called
  once all here-steps have run (when they need values the here-steps
  found, e.g. the source directory).

Here-steps come before job steps. A scheduler (schedulers.py) runs the
job steps, now (direct) or as a batch job (bash script). Only the
`serial` mode exists in 3a; the Mode shape leaves room for mpi(n) and
fanout(k).

Every part runs in its own process (a Shell part in its own bash, with
set -e), its stdin at end of file: in the job script too (a subshell
each, </dev/null), so the direct and scripted runs behave alike.
"""

import collections
import os
import shlex

# How a job step runs: kind ("serial"; later "mpi", "fanout") and a count
Mode = collections.namedtuple("Mode", "kind count")
SERIAL = Mode("serial", 1)
MODES = ("serial",)


class Here:
    """A step run on the host before the job: func(context)."""

    def __init__(self, name, func):
        self.name = name
        self.func = func


class Container:
    """Bash commands run in an image (see SingularityRunner)."""

    def __init__(self, image, commands, alt=None):
        self.image = image
        self.commands = commands
        self.alt = alt


class Shell:
    """Bash lines run on the host in the job directory."""

    def __init__(self, text):
        self.text = text


class JobStep:
    """A step of the job: parts (a list, or a callable(context) giving
    one) run in order in the job directory.
    """

    def __init__(self, name, parts, mode=SERIAL):
        # Only the modes implemented so far
        if mode.kind not in MODES:
            raise ValueError(f"step {name}: mode {mode.kind} is not supported yet")
        self.name = name
        self.parts = parts
        self.mode = mode

    def resolved(self, context):
        """This step with its parts as a list (a callable called now)."""
        parts = self.parts(context) if callable(self.parts) else self.parts
        # Each part must be a Container or a Shell
        for part in parts:
            if not isinstance(part, (Container, Shell)):
                raise TypeError(f"step {self.name}: not a job part: {part!r}")
        return JobStep(self.name, list(parts), self.mode)


class Context:
    """What the steps share: attributes set by the here-steps."""

    def __init__(self, **values):
        self.__dict__.update(values)


def split(steps):
    """(here-steps, job steps) of a tool; a Here after a JobStep refused."""
    here, job = [], []
    for step in steps:
        # Here-steps run before the job, so none may follow a job step
        if isinstance(step, Here):
            if job:
                raise ValueError(f"here-step {step.name} comes after job step {job[-1].name}")
            here.append(step)
        elif isinstance(step, JobStep):
            job.append(step)
        else:
            raise TypeError(f"not a step: {step!r}")
    return here, job


def run_here(steps, context):
    """Run the here-steps of `steps` on the host, in order."""
    for step in split(steps)[0]:
        step.func(context)


def job_steps(steps, context):
    """The job steps of `steps`, their parts resolved with the context."""
    return [step.resolved(context) for step in split(steps)[1]]


def part_command(part, runner, job_dir):
    """The bash text running one part from the job directory (in a job
    script): the runner's path note (echo) and command line, or the
    lines in a subshell with set -e; stdin from /dev/null either way.
    """
    # A container run: the note the runner shows, then its exact command line
    if isinstance(part, Container):
        note = "echo " + shlex.quote(runner.path_note(job_dir, part.alt))
        return note + "\n" + runner.command_text(part.image, part.commands, job_dir,
                                                  part.alt) + " </dev/null"
    # Shell lines: their own subshell, stopping at the first failure
    return "(\nset -e\n" + part.text + "\n) </dev/null"


def render_steps(steps, runner, job_dir):
    """The bash text of the job steps (resolved JobSteps), for a job
    script: it goes to the job directory, then runs each part in order
    and stops at the first failure (set -e). No #! or batch lines (the
    scheduler adds them).
    """
    job_dir = os.path.abspath(job_dir)
    # Stop at the first failure; start in the job directory
    lines = ["set -e", "cd " + shlex.quote(job_dir)]
    # Each step: a comment naming it, then its parts
    for step in steps:
        lines.append("")
        lines.append("# step: " + step.name)
        for part in step.parts:
            lines.append(part_command(part, runner, job_dir))
    return "\n".join(lines) + "\n"
