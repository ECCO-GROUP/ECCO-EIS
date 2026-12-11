"""Tests of the steps (emu.run.steps) and the schedulers
(emu.run.schedulers): here-steps run on the host before the job; job
steps (container commands and shell lines) run in order in the run dir
and stop at the first failure; the job rendered as bash passes bash -n,
holds the runner's exact command lines and does what the direct run does;
the PBS scheduler's script (#PBS lines, walltime, -o, the steps, the
script moved to output/) gives the same output/ as the direct run, and
is submitted with a fake qsub (or the command printed).
"""

import os
import shlex
import subprocess

import pytest

import fakes
from emu.run import files
from emu.run.runner import SingularityRunner
from emu.run.schedulers import (DirectScheduler, JobFailed, PbsScheduler, SchedulerError,
                                 choose_walltime, job_script)
from emu.settings import Site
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
    # The path note is echoed just before the container's command line
    note = "echo " + shlex.quote(w.runner.path_note(str(w.run), container.alt))
    assert note + "\n" + w.runner.command_text(container.image, container.commands,
                                                str(w.run), container.alt) in text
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


# PBS scheduler

def pbs_site(walltime="02:00:00"):
    """Site settings with PBS lines and a default walltime."""
    return Site("/site.json", "/inputs", batch_system="pbs",
                directives=["-l select=1:ncpus=1:model=bro", "-q devel"], walltime=walltime)


def tool_steps(w, run_dir):
    """Steps like samp's: a here-step making <run>/temp, then job steps
    run in temp/ ending with the post-run moves into ../output.
    """
    def setup(ctx):
        # The run dir and its temp/, as the spec step makes them
        (run_dir / "temp").mkdir(parents=True)
        (run_dir / "temp" / "samp.info").write_text("from /inside_alt\n")
        ctx.alt = str(w.inputs / "emu_ref" / "diags")

    def calc(ctx):
        # The calculation in the image, then the sed and the moves
        return [Container(w.image, 'echo "$FAKE_INSIDE_ALT" > samp.txt\necho m > x_mask_C',
                          alt=ctx.alt),
                Shell('sed -i "s| /inside_alt| %s|g" samp.info\nmkdir ../output\n'
                      'mv samp.info samp.txt ../output' % ctx.alt),
                Shell(files.bash_snippet(".", "../output", "*mask_C"))]
    return [Here("setup", setup), JobStep("calc", calc)]


def prepared(w, run_dir):
    """Run tool_steps' here-steps; (resolved job steps, temp dir)."""
    steps = tool_steps(w, run_dir)
    ctx = Context()
    run_here(steps, ctx)
    return job_steps(steps, ctx), run_dir / "temp"


@pytest.fixture
def qsub(tmp_path, monkeypatch):
    """The fake qsub first on PATH; its log file."""
    bin_dir = tmp_path / "qsub_bin"
    fakes.install_qsub(bin_dir)
    monkeypatch.setenv("PATH", "%s%s%s" % (bin_dir, os.pathsep, os.environ["PATH"]))
    log = tmp_path / "qsub.log"
    monkeypatch.setenv("FAKE_QSUB_LOG", str(log))
    monkeypatch.delenv("FAKE_QSUB_FAIL", raising=False)
    return log


def test_choose_walltime_order():
    site = pbs_site()
    mine = {"pbs": {"walltime": "03:00:00"}}
    assert choose_walltime("00:30:00", site, mine) == "00:30:00"
    assert choose_walltime(None, site, mine) == "03:00:00"
    assert choose_walltime(None, site, {}) == "02:00:00"
    assert choose_walltime(None, pbs_site(walltime=None), {}, default="00:05:00") == "00:05:00"
    assert choose_walltime(None, None, {}, default="00:05:00") == "00:05:00"
    with pytest.raises(SchedulerError, match="--walltime"):
        choose_walltime("1h", site, {})
    with pytest.raises(SchedulerError, match="settings.json"):
        choose_walltime(None, site, {"pbs": {"walltime": "x"}})
    # A trailing newline is not HH:MM:SS (it would split the #PBS line)
    with pytest.raises(SchedulerError, match="--walltime"):
        choose_walltime("00:30:00\n", site, {})


def test_pbs_script_contents(world, qsub):
    w = world
    run_dir = w.tmp / "emu_samp_m_2_1"
    resolved, temp = prepared(w, run_dir)
    personal = {"pbs": {"directives": ["-W group_list=g12345", "-q devel"]}}
    sched = PbsScheduler(w.runner, "samp", site=pbs_site(), personal=personal,
                         walltime="00:10:00", submit=False, out=lambda m: None)
    assert sched.run(resolved, str(temp)) is None
    path = sched.script_path(str(temp))
    assert path == str(temp / "pbs_samp.sh")
    text = (temp / "pbs_samp.sh").read_text()
    lines = text.splitlines()
    # The #PBS lines: fixed ones, the walltime, -o the run dir, site then personal (once)
    assert lines[:8] == ["#!/bin/bash",
                         "#PBS -S /bin/bash",
                         "#PBS -l walltime=00:10:00",
                         "#PBS -j oe",
                         "#PBS -o %s/" % run_dir,
                         "#PBS -l select=1:ncpus=1:model=bro",
                         "#PBS -q devel",
                         "#PBS -W group_list=g12345"]
    assert text.count("-q devel") == 1
    # The steps: the runner's command line and the post-run moves
    container = resolved[0].parts[0]
    assert w.runner.command_text(container.image, container.commands, str(temp),
                                 container.alt) in text
    assert "mkdir ../output" in text and "sed -i" in text
    assert files.bash_snippet(".", "../output", "*mask_C") in text
    # The last step moves the script itself to output/
    assert "# step: move the job script" in text
    assert "mv %s/pbs_samp.sh %s/output/" % (temp, run_dir) in text.split(
        "# step: move the job script")[1]
    assert os.access(path, os.X_OK)
    assert subprocess.run(["bash", "-n", path]).returncode == 0
    # Not submitted
    assert not qsub.exists()


def test_pbs_walltime_defaults_to_site_and_personal(world, qsub):
    w = world
    for name, personal, expect in (("a", {}, "02:00:00"),
                                   ("b", {"pbs": {"walltime": "04:00:00"}}, "04:00:00")):
        resolved, temp = prepared(w, w.tmp / name)
        sched = PbsScheduler(w.runner, "samp", site=pbs_site(), personal=personal,
                             submit=False, out=lambda m: None)
        sched.run(resolved, str(temp))
        assert "#PBS -l walltime=%s\n" % expect in (temp / "pbs_samp.sh").read_text()


def test_pbs_script_gives_same_output_as_direct(world, qsub):
    w = world
    trees = {}
    for kind in ("direct", "pbs"):
        run_dir = w.tmp / kind / "emu_samp_run"
        resolved, temp = prepared(w, run_dir)
        if kind == "direct":
            DirectScheduler(w.runner).run(resolved, str(temp))
        else:
            sched = PbsScheduler(w.runner, "samp", site=pbs_site(), submit=False,
                                 out=lambda m: None)
            path = sched.write(resolved, str(temp))
            # Run as BATCH_COMMAND=bash would, from elsewhere
            assert subprocess.run(["bash", path], cwd=str(w.tmp)).returncode == 0
            # The script ended in output/; take it out to compare the rest
            assert not os.path.exists(path)
            moved = run_dir / "output" / "pbs_samp.sh"
            assert moved.read_text().startswith("#!/bin/bash\n#PBS")
            moved.unlink()
        trees[kind] = (tree(run_dir / "output"), tree(run_dir / "temp"))
    assert trees["direct"] == trees["pbs"]
    output = trees["pbs"][0]
    assert sorted(output) == ["samp.info", "samp.txt", "x_mask_C"]
    assert output["samp.info"].decode() == "from %s\n" % (w.inputs / "emu_ref" / "diags")


def test_pbs_failed_job_keeps_script_in_temp(world, qsub):
    w = world
    run_dir = w.tmp / "emu_samp_fail"
    (run_dir / "temp").mkdir(parents=True)
    steps = [JobStep("bad", [Shell("false")])]
    sched = PbsScheduler(w.runner, "samp", submit=False, out=lambda m: None)
    path = sched.write(job_steps(steps, Context()), str(run_dir / "temp"))
    assert subprocess.run(["bash", path]).returncode != 0
    assert os.path.exists(path) and not (run_dir / "output").exists()


def test_pbs_submits_with_qsub_and_prints_job_id(world, qsub):
    w = world
    resolved, temp = prepared(w, w.tmp / "emu_samp_sub")
    said = []
    sched = PbsScheduler(w.runner, "samp", site=pbs_site(), out=said.append)
    job_id = sched.run(resolved, str(temp))
    assert job_id == "25443584.pbspl1.nas.nasa.gov"
    path = str(temp / "pbs_samp.sh")
    # qsub run from temp/ with the script
    assert qsub.read_text() == "cwd=%s %s\n" % (temp, path)
    assert any(job_id in line for line in said)
    # Submitting doesn't run the job
    assert not (w.tmp / "emu_samp_sub" / "output").exists()


def test_pbs_no_submit_prints_command(world, qsub):
    w = world
    resolved, temp = prepared(w, w.tmp / "emu_samp_ns")
    said = []
    sched = PbsScheduler(w.runner, "samp", site=pbs_site(), submit=False, out=said.append)
    assert sched.run(resolved, str(temp)) is None
    assert "qsub %s" % (temp / "pbs_samp.sh") in "\n".join(said)
    assert not qsub.exists()


def test_pbs_failing_qsub_reported(world, qsub, monkeypatch):
    w = world
    monkeypatch.setenv("FAKE_QSUB_FAIL", "1")
    resolved, temp = prepared(w, w.tmp / "emu_samp_qf")
    sched = PbsScheduler(w.runner, "samp", site=pbs_site(), out=lambda m: None)
    with pytest.raises(SchedulerError, match="qsub failed: qsub: Unauthorized Request") as info:
        sched.run(resolved, str(temp))
    assert str(temp / "pbs_samp.sh") in str(info.value)


def test_pbs_no_qsub_on_host_reported(world):
    w = world
    resolved, temp = prepared(w, w.tmp / "emu_samp_nq")
    sched = PbsScheduler(w.runner, "samp", site=pbs_site(), out=lambda m: None,
                         which=lambda name: None)
    with pytest.raises(SchedulerError, match="qsub was not found"):
        sched.run(resolved, str(temp))


def test_pbs_existing_script_not_overwritten(world, qsub):
    w = world
    resolved, temp = prepared(w, w.tmp / "emu_samp_ex")
    (temp / "pbs_samp.sh").write_text("old\n")
    sched = PbsScheduler(w.runner, "samp", submit=False, out=lambda m: None)
    with pytest.raises(SchedulerError, match="Can't write"):
        sched.run(resolved, str(temp))
    assert (temp / "pbs_samp.sh").read_text() == "old\n"


def test_pbs_run_dir_with_spaces_refused(world):
    w = world
    resolved, temp = prepared(w, w.tmp / "a b" / "emu_samp")
    sched = PbsScheduler(w.runner, "samp", submit=False, out=lambda m: None)
    with pytest.raises(SchedulerError, match="spaces"):
        sched.run(resolved, str(temp))


def test_pbs_bad_walltime_refused_before_anything(world):
    with pytest.raises(SchedulerError, match="HH:MM:SS"):
        PbsScheduler(world.runner, "samp", walltime="10")


def test_pbs_extra_directives_after_saved_ones(world, qsub):
    # This job's own lines (--pbs-directive) come after the saved ones, once
    w = world
    resolved, temp = prepared(w, w.tmp / "x")
    sched = PbsScheduler(w.runner, "samp", site=pbs_site(),
                         personal={"pbs": {"directives": ["-q devel"]}}, submit=False,
                         out=lambda m: None, directives=["-W group_list=g1", "-q devel"])
    sched.run(resolved, str(temp))
    text = (temp / "pbs_samp.sh").read_text()
    assert "#PBS -q devel\n#PBS -W group_list=g1\n" in text and text.count("-q devel") == 1


def test_pbs_check_before_running(world, tmp_path):
    # qsub missing (when submitting) and spaces in cwd are found up front
    w = world
    none = PbsScheduler(w.runner, "samp", which=lambda name: None)
    with pytest.raises(SchedulerError, match="qsub was not found"):
        none.check(str(tmp_path))
    PbsScheduler(w.runner, "samp", submit=False, which=lambda name: None).check(str(tmp_path))
    found = PbsScheduler(w.runner, "samp", which=lambda name: "/usr/bin/qsub")
    found.check(str(tmp_path))
    with pytest.raises(SchedulerError, match="spaces"):
        found.check(str(tmp_path / "a b"))
