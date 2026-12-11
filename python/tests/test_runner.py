"""Tests of the Singularity runner (emu.run.runner): its command line,
running commands in the run directory through the fake singularity,
stdout left alone, stdin fed line by line, the exit status, and a
missing image refused.
"""

import time

import pytest

import fakes
from emu.run.runner import RunnerError, SingularityRunner


@pytest.fixture
def world(tmp_path, monkeypatch):
    """A fake tools image, inputs, a host EMU dir, a run dir, and the fake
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
    log = tmp_path / "exec.log"
    # The fake singularity on PATH, logging its exec calls
    for key, value in fakes.fake_env(bin_dir, log).items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("emu_exe", raising=False)

    class World:
        pass
    w = World()
    w.image, w.inputs, w.emu_dir, w.run, w.log = image, inputs, emu_dir, run, log
    w.runner = SingularityRunner(str(emu_dir), str(inputs))
    return w


def test_command_line_binds(world):
    w = world
    args = w.runner.command_line(str(w.image), "ls", str(w.run))
    assert args == ["singularity", "exec",
                    "--bind", "%s:/ecco/emu:ro" % w.emu_dir,
                    "--bind", "%s:/emu_input_dir:ro" % w.inputs,
                    "--bind", "%s:/inside_out" % w.run,
                    str(w.image), "bash", "-c", "cd /inside_out\nls"]


def test_command_line_with_alt(world):
    w = world
    alt = w.inputs / "emu_ref" / "diags"
    args = w.runner.command_line(str(w.image), "ls", str(w.run), alt=str(alt))
    assert args[8:10] == ["--bind", "%s:/inside_alt:ro" % alt]
    assert args[10] == str(w.image)


def test_command_text_is_shell_quoted(world):
    w = world
    text = w.runner.command_text(str(w.image), "./samp.x 1 /inside_alt", str(w.run))
    assert text.startswith("singularity exec --bind ")
    assert "'cd /inside_out\n./samp.x 1 /inside_alt'" in text


def test_missing_image_refused(world):
    w = world
    missing = str(w.image) + ".nope"
    with pytest.raises(RunnerError, match="nope"):
        w.runner.command_line(missing, "ls", str(w.run))
    with pytest.raises(RunnerError, match="nope"):
        w.runner.run(missing, "ls", str(w.run))


@pytest.mark.parametrize("char", [":", ","])
@pytest.mark.parametrize("which", ["emu_dir", "input_dir", "cwd", "alt"])
def test_bind_separators_in_paths_refused(world, tmp_path, char, which):
    # ':' and ',' separate --bind specs: such paths are refused, named
    w = world
    odd = tmp_path / ("a%sb" % char)
    odd.mkdir()
    runner = SingularityRunner(str(odd) if which == "emu_dir" else str(w.emu_dir),
                               str(odd) if which == "input_dir" else str(w.inputs))
    cwd = str(odd) if which == "cwd" else str(w.run)
    alt = str(odd) if which == "alt" else None
    with pytest.raises(RunnerError, match="can't bind") as caught:
        runner.command_line(str(w.image), "ls", cwd, alt=alt)
    assert str(odd) in str(caught.value)


def test_runs_in_cwd_and_returns_status(world):
    w = world
    status = w.runner.run(str(w.image), "pwd > where.txt\nexit 3", str(w.run))
    assert status == 3
    assert (w.run / "where.txt").read_text().strip() == str(w.run)
    assert "/inside_out" in w.log.read_text()


def test_alt_bound(world):
    w = world
    alt = w.inputs / "emu_ref" / "diags"
    status = w.runner.run(str(w.image), 'echo "$FAKE_INSIDE_ALT" > alt.txt', str(w.run),
                          alt=str(alt))
    assert status == 0
    assert (w.run / "alt.txt").read_text().strip() == str(alt)
    assert "%s:/inside_alt:ro" % alt in w.log.read_text()


def test_stdout_not_captured(world, capfd):
    w = world
    status = w.runner.run(str(w.image), "echo hello from inside; echo oops >&2", str(w.run))
    assert status == 0
    out, err = capfd.readouterr()
    assert "hello from inside" in out
    assert "oops" in err


def test_path_note_names_host_dirs(world):
    w = world
    alt = w.inputs / "emu_ref" / "diags"
    assert w.runner.path_note(str(w.run)) == \
        "     (In the container, /inside_out is %s)" % w.run
    assert w.runner.path_note(str(w.run), alt=str(alt)) == \
        "     (In the container, /inside_out is %s and /inside_alt is %s)" % (w.run, alt)


def test_path_note_shown_before_program_output(world, capfd):
    w = world
    alt = w.inputs / "emu_ref" / "diags"
    status = w.runner.run(str(w.image), "echo from the program", str(w.run), alt=str(alt))
    assert status == 0
    out, _ = capfd.readouterr()
    assert out.index("/inside_alt is %s)" % alt) < out.index("from the program")


def test_stdin_fed_line_by_line(world):
    w = world
    got = w.run / "got.txt"

    def lines():
        # Each next line only once the child has read the one before: a
        # runner that didn't flush each line would hang here (timeout)
        for n, line in enumerate(["first", "second\n", "third"]):
            if n:
                deadline = time.time() + 10
                while (not got.exists() or len(got.read_text().splitlines()) < n):
                    assert time.time() < deadline, "line %d never reached the child" % n
                    time.sleep(0.01)
            yield line

    script = ("while read -r x; do echo \"$x\" >> got.txt; done\n"
              "echo done >> got.txt")
    status = w.runner.run(str(w.image), script, str(w.run), stdin=lines())
    assert status == 0
    # Every line arrived, then end of file (the loop ended)
    assert got.read_text() == "first\nsecond\nthird\ndone\n"


def test_stdin_empty_is_end_of_file(world):
    w = world
    status = w.runner.run(str(w.image), "read -r x || exit 7", str(w.run), stdin=[])
    assert status == 7


def test_stdin_not_written_after_child_exits(world):
    w = world
    taken = []

    def lines():
        # The child exits without reading; later lines are not taken
        yield "one"
        deadline = time.time() + 10
        while not (w.run / "gone").exists():
            assert time.time() < deadline
            time.sleep(0.01)
        time.sleep(0.3)
        taken.append("asked")
        yield "two"
        taken.append("after")
        yield "three"

    status = w.runner.run(str(w.image), "read -r x; touch gone; exit 0", str(w.run),
                          stdin=lines())
    assert status == 0
    assert "after" not in taken


def test_from_install(tmp_path, world):
    w = world
    prefix = tmp_path / "prefix"
    r = SingularityRunner.from_install(str(w.inputs), {"EMU_HOME": str(prefix)})
    assert r.emu_dir == str(prefix / "ECCO-EIS" / "emu")
    assert r.input_dir == str(w.inputs)


def test_from_install_needs_emu_home(world):
    with pytest.raises(RunnerError, match="EMU_HOME"):
        SingularityRunner.from_install(str(world.inputs), {})


def test_stop_set_and_unsent_line_handed_back(world):
    # Once the program ends: stop is set, and a line taken but not sent
    # goes to on_unsent (not recorded as sent)
    import threading
    w = world
    stop = threading.Event()
    sent, unsent = [], []

    def lines():
        yield "one"
        # Wait until the program has gone before offering the next line
        deadline = time.time() + 10
        while not (w.run / "gone").exists() and time.time() < deadline:
            time.sleep(0.01)
        time.sleep(0.3)
        yield "two"
    status = w.runner.run(str(w.image), "read -r x; touch gone; exit 0", str(w.run),
                          stdin=lines(), on_sent=sent.append, stop=stop,
                          on_unsent=unsent.append)
    assert status == 0 and stop.is_set()
    assert sent == ["one"] and unsent == ["two"]
