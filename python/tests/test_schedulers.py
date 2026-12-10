"""Tests of the steps (emu.run.steps) and the direct scheduler
(emu.run.schedulers): here-steps run on the host before the job; job
steps (container commands and shell lines) run in order in the run dir
and stop at the first failure; the job rendered as bash passes bash -n,
holds the runner's exact command lines and does what the direct run does.
"""

import os
import subprocess

import pytest

import fakes
from emu.run import files
from emu.run.runner import SingularityRunner
from emu.run.schedulers import DirectScheduler, JobFailed, job_script
from emu.run.steps import (Container, Context, Here, JobStep, Mode, Shell, job_steps,
                           render_steps, run_here, split)


@pytest.fixture
def world(tmp_path, monkeypatch):
    """A fake tools image, inputs, host EMU dir, a run dir, and the fake
    singularity first on PATH.
    """
    image = fakes.make_tools_image(tmp_path / "images")
    inputs = fakes.make_inputs(tmp_path / "inputs")
    emu_dir = tmp_path / "prefix" / "ECCO-EIS" / "emu"
    emu_dir.mkdir(parents=True)
    run = tmp_path / "run"
    run.mkdir()
    bin_dir = tmp_path / "bin"
    fakes.install_singularity(bin_dir)
    # The fake singularity on PATH
    for key, value in fakes.fake_env(bin_dir, tmp_path / "exec.log").items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("emu_exe", raising=False)

    class World:
        pass
    w = World()
    w.tmp, w.image, w.inputs, w.run = tmp_path, str(image), inputs, run
    w.runner = SingularityRunner(str(emu_dir), str(inputs))
    return w


def sample_steps(w):
    """Steps like a tool's: a here-step writing a file and choosing the
    alt dir, then job steps mixing container and shell parts (one
    resolved from the context), incl. the moves helper.
    """
    def setup(ctx):
        # On the host, before the job: a file and a value for later steps
        (w.run / "here.txt").write_text("here\n")
        ctx.alt = str(w.inputs / "emu_ref" / "diags")

    def calc(ctx):
        # Parts using what the here-step found
        return [Container(w.image, 'echo "$FAKE_INSIDE_ALT" > alt.txt; echo c >> order.txt',
                          alt=ctx.alt),
                Shell("echo s >> order.txt\nmkdir -p out\necho m > a_mask_C")]
    return [Here("setup", setup),
            JobStep("first", [Shell("cat here.txt > copied.txt\necho 1 >> order.txt")]),
            JobStep("calc", calc),
            JobStep("save", [Shell(files.bash_snippet(".", "out", "*mask_C"))])]


def tree(root):
    """{relative path: bytes} of the regular files under root."""
    out = {}
    for dirpath, _, names in os.walk(root):
        for name in names:
            path = os.path.join(dirpath, name)
            out[os.path.relpath(path, root)] = open(path, "rb").read()
    return out


def test_here_steps_run_on_host_in_order():
    seen = []
    ctx = Context(x=1)
    steps = [Here("a", lambda c: seen.append(("a", c.x))),
             Here("b", lambda c: seen.append("b")),
             JobStep("j", lambda c: seen.append("job parts") or [])]
    run_here(steps, ctx)
    # Only the here-steps ran (job parts not resolved yet), in order
    assert seen == [("a", 1), "b"]


def test_here_after_job_step_refused():
    with pytest.raises(ValueError, match="after job step"):
        split([JobStep("j", []), Here("h", lambda c: None)])


def test_only_serial_mode():
    with pytest.raises(ValueError, match="mpi"):
        JobStep("j", [], mode=Mode("mpi", 4))


def test_bad_part_refused():
    with pytest.raises(TypeError):
        job_steps([JobStep("j", ["echo"])], Context())


def test_direct_runs_job_steps_in_order_in_run_dir(world):
    w = world
    steps = sample_steps(w)
    ctx = Context()
    run_here(steps, ctx)
    DirectScheduler(w.runner).run(job_steps(steps, ctx), str(w.run))
    assert (w.run / "copied.txt").read_text() == "here\n"
    assert (w.run / "order.txt").read_text() == "1\nc\ns\n"
    assert (w.run / "alt.txt").read_text().strip() == ctx.alt
    assert (w.run / "out" / "a_mask_C").read_text() == "m\n"
    assert not (w.run / "a_mask_C").exists()


def test_direct_stops_at_first_failure(world):
    w = world
    steps = [JobStep("one", [Shell("echo 1 >> order.txt")]),
             JobStep("two", [Shell("echo 2 >> order.txt\nfalse\necho 2b >> order.txt"),
                             Shell("echo never >> order.txt")]),
             JobStep("three", [Shell("echo 3 >> order.txt")])]
    with pytest.raises(JobFailed, match="two") as info:
        DirectScheduler(w.runner).run(job_steps(steps, Context()), str(w.run))
    assert info.value.status == 1
    assert (w.run / "order.txt").read_text() == "1\n2\n"


def test_direct_container_failure_stops(world):
    w = world
    steps = [JobStep("box", [Container(w.image, "exit 5")]),
             JobStep("after", [Shell("touch after")])]
    with pytest.raises(JobFailed) as info:
        DirectScheduler(w.runner).run(job_steps(steps, Context()), str(w.run))
    assert (info.value.step, info.value.status) == ("box", 5)
    assert not (w.run / "after").exists()


def test_rendered_job_has_runner_lines_and_passes_bash_n(world):
    w = world
    steps = sample_steps(w)
    ctx = Context()
    run_here(steps, ctx)
    resolved = job_steps(steps, ctx)
    text = job_script(resolved, w.runner, str(w.run), ["#PBS -l walltime=00:10:00"])
    assert text.startswith("#!/bin/bash\n#PBS -l walltime=00:10:00\n")
    # The runner's exact command line for the container part
    container = resolved[1].parts[0]
    assert w.runner.command_text(container.image, container.commands, str(w.run),
                                 container.alt) in text
    assert "# step: calc" in text
    script = w.tmp / "job.sh"
    script.write_text(text)
    assert subprocess.run(["bash", "-n", str(script)]).returncode == 0


def test_rendered_job_does_what_direct_does(world, tmp_path):
    w = world
    # The direct run in one directory, the script in another
    runs = {}
    for kind in ("direct", "script"):
        w.run = tmp_path / kind
        w.run.mkdir()
        steps = sample_steps(w)
        ctx = Context()
        run_here(steps, ctx)
        resolved = job_steps(steps, ctx)
        if kind == "direct":
            DirectScheduler(w.runner).run(resolved, str(w.run))
        else:
            script = tmp_path / "job.sh"
            script.write_text(job_script(resolved, w.runner, str(w.run)))
            # Run from elsewhere: the script goes to the run dir itself
            assert subprocess.run(["bash", str(script)], cwd=str(tmp_path)).returncode == 0
        runs[kind] = tree(w.run)
    assert runs["direct"] == runs["script"]
    assert "out/a_mask_C" in runs["script"]


def test_rendered_job_stops_at_first_failure(world):
    w = world
    steps = [JobStep("one", [Shell("echo 1 >> order.txt\nfalse\necho 1b >> order.txt")]),
             JobStep("two", [Shell("echo 2 >> order.txt")])]
    script = w.tmp / "job.sh"
    script.write_text(job_script(job_steps(steps, Context()), w.runner, str(w.run)))
    assert subprocess.run(["bash", str(script)]).returncode != 0
    assert (w.run / "order.txt").read_text() == "1\n"


def test_render_steps_quotes_job_dir(world, tmp_path):
    w = world
    odd = tmp_path / "a b"
    odd.mkdir()
    text = render_steps(job_steps([JobStep("s", [Shell("touch x")])], Context()),
                        w.runner, str(odd))
    assert "cd '%s'" % odd in text
    script = tmp_path / "j.sh"
    script.write_text(text)
    assert subprocess.run(["bash", str(script)]).returncode == 0
    assert (odd / "x").exists()
