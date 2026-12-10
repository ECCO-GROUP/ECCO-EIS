"""Tests of the Sampling Tool of `emu run` (emu.tools.samp): its prompt
and message texts are 1.2a's (extracted from emu/singularity/emu_samp.sh,
so a change on either side fails here), the state/control question is
asked again until 1 or 2, the source directory defaults to the input path
string as given or is a typed directory resolved as `readlink -f` does,
and the 1.2a aborts (no emu_ref, no such directory).
"""

import io
import os
import shlex
import shutil
from pathlib import Path

import pytest

import fakes
from emu.run.answers import Answers
from emu.run.runner import SingularityRunner
from emu.run.steps import Context
from emu.tools import ToolAbort
from emu.tools import samp

# Repository paths: python/tests/ -> repo root -> emu/
REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "emu" / "singularity" / "emu_samp.sh"

PUBLIC = "/pub/emu"


def script_echoes(text, last="     Running samp.x"):
    """The texts the script's own `echo` lines show (not those written
    into my_commands.sh), in order, up to (not including) `last`; an
    unquoted variable stays as written (e.g. ${source_dir}).
    """
    texts = []
    for line in text.splitlines():
        # Only echo commands, and not those redirected into a file
        words = line.strip()
        if not (words == "echo" or words.startswith("echo ")) or ">" in words:
            continue
        # echo joins its arguments (quotes removed) with one blank
        shown = " ".join(shlex.split(words)[1:])
        if shown == last:
            break
        texts.append(shown)
    return texts


def samp_texts():
    """samp.py's texts in the script's order, the variables as the script
    writes them.
    """
    return (samp.BANNER
            + [" ", samp.ABORT_NO_INPUT, "$fdum", samp.ABORT_RUN_SETUP, samp.ABORT_TO_DOWNLOAD]
            + [" ", samp.STEP2, " ", samp.ASK_ISAMP, samp.INVALID_ISAMP,
               samp.SAMPLING_STATE, samp.SAMPLING_CONTROL]
            + [" ", samp.DEFAULT_DIR, "${source_dir}", " ", samp.ASK_SOURCE]
            + [" ", samp.DEFAULT_CHOSEN]
            + [samp.NO_DIR + " ${ftext} " + samp.NO_DIR_END, samp.ABORT_SAMP, " "]
            + [samp.ALTERNATE_CHOSEN, "${source_dir}"])


def replay(lines):
    """Answers replaying `lines` (as an answers file does), and its screen."""
    screen = io.StringIO()
    answers = Answers("samp", "vT", "v4r4-llc90-flux", out=screen, lines=lines,
                      source="answers.txt")
    return answers, screen


def inputs(tmp_path):
    """An input directory with emu_ref/diags; returns its path string."""
    root = tmp_path / "inputs"
    (root / "emu_ref" / "diags").mkdir(parents=True)
    return str(root)


# --- the texts are 1.2a's ---

def test_extractor_reads_echo_lines():
    # Quotes removed, arguments joined, redirected echoes skipped
    text = ('echo " "\necho\n  echo "a " ${x} " b"\necho \'x\' >> my_commands.sh\n'
            'echo $y\necho "     Running samp.x"\necho "after"\n')
    assert script_echoes(text) == [" ", "", "a  ${x}  b", "$y"]


def test_texts_equal_emu_samp_sh():
    # Every message and prompt up to samp.x, in the script's order
    assert script_echoes(SCRIPT.read_text()) == samp_texts()


# --- start: banner and emu_ref ---

def test_start_shows_banner_with_public_dir(tmp_path):
    answers, screen = replay([])
    samp.start(answers, inputs(tmp_path), PUBLIC)
    shown = screen.getvalue().splitlines()
    assert shown[:4] == samp.BANNER[:4]
    assert shown[-1] == " See /pub/emu/README_samp "


def test_start_without_emu_ref_aborts(tmp_path):
    answers, screen = replay([])
    missing = str(tmp_path / "none")
    with pytest.raises(ToolAbort) as caught:
        samp.start(answers, missing, PUBLIC)
    assert caught.value.status == 1
    # 1.2a's abort message, the path as given
    assert screen.getvalue().splitlines()[len(samp.BANNER):] == [
        " ", "ABORT: EMU Input for Sampling Tool not found;", missing + "/emu_ref",
        "Run /pub/emu/emu_input_setup.sh", "to download emu_ref.",
        # Then how this emu downloads them (not in 1.2a)
        "(or, with this emu: emu inputs fetch --tools samp --dir %s)" % missing]


# --- specify: state/control and the source directory ---

def test_default_state_source_is_input_string(tmp_path):
    # The input path string is kept as given (here with a "/./" in it)
    given = inputs(tmp_path).replace("/inputs", "/./inputs")
    answers, screen = replay(["1", ""])
    assert samp.specify(answers, given) == ("1", given + "/emu_ref/diags")
    assert screen.getvalue().splitlines() == [
        " ", samp.STEP2, " ", samp.ASK_ISAMP, "1", samp.SAMPLING_STATE, " ",
        samp.DEFAULT_DIR, given + "/emu_ref/diags", " ", samp.ASK_SOURCE, "", " ",
        samp.DEFAULT_CHOSEN]
    assert answers.lines == ["1", ""]


def test_default_control_source(tmp_path):
    given = inputs(tmp_path)
    answers, screen = replay(["2", ""])
    assert samp.specify(answers, given) == (
        "2", given + "/forcing/other/flux-forced/forcing_weekly")
    assert samp.SAMPLING_CONTROL in screen.getvalue().splitlines()


def test_invalid_isamp_asked_again(tmp_path):
    answers, screen = replay(["3", "x", " 2 ", ""])
    assert samp.specify(answers, inputs(tmp_path))[0] == "2"
    shown = screen.getvalue().splitlines()
    assert shown.count(samp.ASK_ISAMP) == 3
    assert shown.count(samp.INVALID_ISAMP) == 2
    assert answers.lines == ["3", "x", "2", ""]


def test_typed_dir_resolved_relative_to_cwd(tmp_path):
    # A relative name through a symlink: readlink -f's full real path
    real = tmp_path / "runs" / "diags"
    real.mkdir(parents=True)
    (tmp_path / "here").mkdir()
    os.symlink(str(tmp_path / "runs"), str(tmp_path / "here" / "link"))
    answers, screen = replay(["1", "link/diags/"])
    isamp, source = samp.specify(answers, inputs(tmp_path), cwd=str(tmp_path / "here"))
    assert source == os.path.realpath(str(real))
    assert screen.getvalue().splitlines()[-2:] == [samp.ALTERNATE_CHOSEN, source]


def test_typed_absolute_dir(tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    answers, _ = replay(["1", str(other)])
    assert samp.specify(answers, inputs(tmp_path), cwd="/")[1] == os.path.realpath(str(other))


def test_typed_dir_uses_current_directory_by_default(tmp_path, monkeypatch):
    (tmp_path / "mine").mkdir()
    monkeypatch.chdir(tmp_path)
    answers, _ = replay(["1", "mine"])
    assert samp.specify(answers, inputs(tmp_path))[1] == os.path.realpath(str(tmp_path / "mine"))


def test_nonexistent_dir_aborts(tmp_path):
    answers, screen = replay(["1", "nowhere"])
    with pytest.raises(ToolAbort) as caught:
        samp.specify(answers, inputs(tmp_path), cwd=str(tmp_path))
    assert caught.value.status == 1
    # 1.2a's message, as bash's echo shows it
    assert screen.getvalue().splitlines()[-3:] == [
        "Directory  nowhere  does not exist.", "Aborting EMU Sampling Tool.", " "]


# --- the spec step: setup, samp.x and the moves into temp/ (fakes) ---

@pytest.fixture
def world(tmp_path, monkeypatch):
    """A fake tools image, inputs, a host EMU dir holding 1.2a's
    setup_samp.sh and data.ecco_adj, an empty run parent, the fake
    singularity first on PATH, and a Context for samp's here-steps.
    """
    image = fakes.make_tools_image(tmp_path / "images")
    input_dir = str(fakes.make_inputs(tmp_path / "inputs"))
    # The host EMU dir (bound at /ecco/emu): the real setup script and namelist
    emu_dir = tmp_path / "prefix" / "ECCO-EIS" / "emu"
    emu_dir.mkdir(parents=True)
    shutil.copy(str(REPO / "emu" / "setup_samp.sh"), str(emu_dir / "setup_samp.sh"))
    shutil.copyfile(str(REPO / "emu" / "data.ecco_adj"), str(emu_dir / "data.ecco_adj"))
    run = tmp_path / "run"
    run.mkdir()
    # The fake singularity on PATH, logging its execs
    bin_dir = tmp_path / "bin"
    fakes.install_singularity(bin_dir)
    log = tmp_path / "exec.log"
    for key, value in fakes.fake_env(bin_dir, log).items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("emu_exe", raising=False)

    class World:
        pass
    w = World()
    w.image, w.input_dir, w.emu_dir, w.run, w.log = str(image), input_dir, emu_dir, run, log
    w.runner = SingularityRunner(str(emu_dir), input_dir)
    return w


def context(w, lines):
    """samp's Context for world w, replaying `lines`; and its screen."""
    answers, screen = replay(lines)
    ctx = Context(answers=answers, runner=w.runner, image=w.image, input_dir=w.input_dir,
                  public_dir=PUBLIC, cwd=str(w.run))
    return ctx, screen


EXAMPLE1 = ["1", ""] + fakes.SAMP_EXAMPLE1
RUN_DIR = "emu_samp_m_2_45_585_1"


def test_setup_dir_files_as_emu_sh(world):
    # emu.sh's files: the container's EMU dir, and the input path as given
    w = world
    samp.write_setup_dirs(str(w.run), w.input_dir)
    assert (w.run / "tool_setup_dir").read_text() == "/ecco\n"
    assert (w.run / "input_setup_dir").read_text() == w.input_dir + "\n"


def test_setup_step_copies_samp_x_and_namelist(world):
    w = world
    ctx, screen = context(w, [])
    samp.setup(ctx)
    # setup_samp.sh's copies into the run parent
    assert os.access(str(w.run / "samp.x"), os.X_OK)
    assert (w.run / "data.ecco_adj").read_text() == (w.emu_dir / "data.ecco_adj").read_text()
    assert screen.getvalue().splitlines()[-2:] == ["**** Step 1: Tool Setup",
                                                   "     Running setup_samp.sh"]
    # Run in the tools image, without the source dir
    assert "/inside_alt" not in w.log.read_text()


def test_example1_spec_files(world):
    w = world
    ctx, screen = context(w, EXAMPLE1)
    for step in samp.here_steps():
        step.func(ctx)
    run_dir = w.run / RUN_DIR
    temp = run_dir / "temp"
    # samp.dir_out line 1 is used: the run dir under the run parent
    assert ctx.run_dir == str(run_dir)
    assert ctx.temp_dir == str(temp)
    assert ctx.isamp == "1"
    assert ctx.source_dir == w.input_dir + "/emu_ref/diags"
    # The files moved into temp/, as Phase 0's layout
    assert sorted(p.name for p in temp.iterdir()) == [
        "data.ecco", "input_setup_dir", "objf_1_mask_C", "samp.dir_out", "samp.info",
        "tool_setup_dir"]
    assert (temp / "tool_setup_dir").read_text() == "/ecco\n"
    assert (temp / "input_setup_dir").read_text() == "/emu_input_dir\n"
    assert (temp / "samp.dir_out").read_text().splitlines()[1] == (
        "/inside_out/" + RUN_DIR + "/temp")
    assert "State sampled from   /inside_alt" in (temp / "samp.info").read_text()
    # What stays in the run parent
    assert sorted(p.name for p in w.run.iterdir()) == [
        "data.ecco_adj", RUN_DIR, "objf_1_mask_T", "objf_mask_T", "samp.x"]
    # samp.x ran as `samp.x 1 /inside_alt` with the source bound read-only
    execs = w.log.read_text().splitlines()
    assert len(execs) == 2
    assert "%s:/inside_alt:ro" % ctx.source_dir in execs[1]
    assert "/inside_alt" not in execs[0]
    shown = screen.getvalue()
    assert "     Running samp.x" in shown
    # Every answer recorded: the bash ones, then those fed to samp.x
    assert ctx.answers.lines == EXAMPLE1


def test_samp_x_command_line(world, monkeypatch):
    # The exact commands and alt dir given to the runner for samp.x
    w = world
    calls = []
    monkeypatch.setattr(w.runner, "run", lambda image, commands, cwd, alt=None, stdin=None,
                        on_sent=None, **more: calls.append((image, commands, cwd, alt)) or 0)
    ctx, _ = context(w, ["m"])
    ctx.isamp, ctx.source_dir = "2", "/data/forcing"
    (w.run / "samp.dir_out").write_text("emu_samp_x\n/inside_out/emu_samp_x/temp\n")
    samp.run_samp_x(ctx)
    assert calls == [(w.image, "./samp.x 2 /inside_alt", str(w.run), "/data/forcing")]
    assert (w.run / "input_setup_dir").read_text() == "/emu_input_dir\n"


def test_symlinked_mask_moved_by_the_helper(world, monkeypatch):
    # A mask given as a link: its target copied into temp/, the link relinked
    w = world
    monkeypatch.setenv("FAKE_SAMP_MASK_LINK", "my_mask")
    ctx, _ = context(w, EXAMPLE1)
    for step in samp.here_steps():
        step.func(ctx)
    temp = w.run / RUN_DIR / "temp"
    assert os.readlink(str(temp / "objf_1_mask_C")) == "./my_mask"
    assert (temp / "my_mask").read_bytes() == (w.run / "my_mask").read_bytes()
    assert not os.path.lexists(str(w.run / "objf_1_mask_C"))


def test_short_answers_file_reported(world):
    w = world
    ctx, _ = context(w, EXAMPLE1[:5])
    with pytest.raises(ToolAbort) as caught:
        for step in samp.here_steps():
            step.func(ctx)
    assert "samp.x failed" in str(caught.value)
    assert "answers file may be too short" in str(caught.value)


def test_missing_samp_dir_out_aborts(world):
    # samp.x stops without samp.dir_out (no grid file): 1.2a's message
    w = world
    os.remove(os.path.join(w.input_dir, "emu_ref", "XC.data"))
    ctx, screen = context(w, EXAMPLE1)
    with pytest.raises(ToolAbort) as caught:
        for step in samp.here_steps():
            step.func(ctx)
    assert caught.value.status == 1
    assert screen.getvalue().splitlines()[-1] == "ERROR: samp.dir_out not found. Aborting."


# --- the job: do_samp.x, the sed, output/ and the moves (fakes) ---

ANSWERS_FILE = REPO / "emu" / "tests" / "reference" / "answers" / "1_samp.answers"

# Phase 0's layout of example 1 (runs/ref_1.2a/emu_samp_m_2_45_585_1)
PHASE0_OUTPUT = ["data.ecco", "objf_1_mask_C", "samp.info", "samp.out_4", "samp.step_4",
                 "samp.txt"]
PHASE0_TEMP = ["do_samp.x", "input_setup_dir", "my_commands.sh", "samp.dir_out",
               "samp.dum_data", "tool_setup_dir"]


def run_all(w, ctx, scheduler=None):
    """samp's here-steps, then its job steps run in <run dir>/temp by
    scheduler (direct by default).
    """
    from emu.run.schedulers import DirectScheduler
    from emu.run.steps import job_steps, run_here
    all_steps = samp.steps()
    run_here(all_steps, ctx)
    scheduler = scheduler or DirectScheduler(w.runner)
    return scheduler.run(job_steps(all_steps, ctx), ctx.temp_dir)


def test_example1_answers_file_is_reference_example1():
    # The header, then 1_samp.answers without emu.sh's two answers
    lines = Path(samp.EXAMPLE1_ANSWERS).read_text().splitlines()
    assert lines[0] == "# emu answers v1 tool=samp emu=0.1.0 release=v4r4-llc90-flux"
    assert lines[1:] == ANSWERS_FILE.read_text().splitlines()[2:]
    assert lines[1:] == ["1", ""] + fakes.SAMP_EXAMPLE1


def test_example1_answers_file_is_package_data():
    # pyproject.toml ships the tools' answers files
    text = (REPO / "python" / "pyproject.toml").read_text()
    assert '"tools/answers/*.txt"' in text


def test_job_parts_as_emu_samp_sh(world):
    # The exact commands of Step 3 and the output, in 1.2a's order
    w = world
    ctx, _ = context(w, [])
    ctx.source_dir = "/data/a dir/emu_ref/diags"
    parts = samp.calculation_parts(ctx)
    container = parts[1]
    assert (container.image, container.alt) == (w.image, ctx.source_dir)
    assert container.commands == ("ln -s ${emu_exe:-${emu_dir}/emu/exe}/do_samp.x .\n"
                                  "./do_samp.x /inside_alt")
    moves = parts[2].text.splitlines()
    assert moves == ["sed -i 's| /inside_alt| /data/a dir/emu_ref/diags|g' samp.info",
                     "mkdir ../output", "mv data.ecco ../output", "mv samp.info ../output",
                     "mv samp.out_* ../output", "mv samp.step_* ../output",
                     "mv samp.txt ../output"]
    from emu.run import files
    assert [p.text for p in parts[3:6]] == [files.bash_snippet("./", "../output", m)
                                           for m in ("*mask_C", "*mask_S", "*mask_W")]
    assert 'echo "    Results are in" $dum' in parts[6].text


def test_sed_replacement_escapes():
    assert samp.sed_replacement(r"/a|b&c\d") == r"/a\|b\&c\\d"


def test_example1_file_drives_whole_run(world, capfd):
    # The example-1 answers file, no terminal: the run as Phase 0's
    w = world
    answers = Answers.from_file(samp.EXAMPLE1_ANSWERS, "samp", "0.1.0", "v4r4-llc90-flux",
                                out=io.StringIO())
    ctx = Context(answers=answers, runner=w.runner, image=w.image, input_dir=w.input_dir,
                  public_dir=PUBLIC, cwd=str(w.run))
    run_all(w, ctx)
    run_dir = w.run / RUN_DIR
    output, temp = run_dir / "output", run_dir / "temp"
    assert sorted(p.name for p in run_dir.iterdir()) == ["output", "temp"]
    assert sorted(p.name for p in output.iterdir()) == PHASE0_OUTPUT
    assert sorted(p.name for p in temp.iterdir()) == PHASE0_TEMP
    # samp.info holds the input path string as given
    info = (output / "samp.info").read_text()
    assert "State sampled from   %s/emu_ref/diags\n" % w.input_dir in info
    assert "/inside_alt" not in info
    # do_samp.x linked from the image's programs; read the source at /inside_alt
    assert os.path.islink(str(temp / "do_samp.x"))
    assert os.readlink(str(temp / "do_samp.x")).endswith("/do_samp.x")
    assert (temp / "samp.dum_data").read_text().splitlines()[0].startswith(
        "/inside_alt/state_2d_set1_mon.")
    assert (temp / "my_commands.sh").read_text() == (
        "#!/bin/bash\ncd /inside_out\nln -s ${emu_exe:-${emu_dir}/emu/exe}/do_samp.x .\n"
        "./do_samp.x /inside_alt\n")
    # The mask is a regular file in output/, no longer in temp/
    assert not os.path.islink(str(output / "objf_1_mask_C"))
    # Both execs after samp.x: do_samp.x with the source bound read-only
    execs = w.log.read_text().splitlines()
    assert len(execs) == 3
    assert "%s:/inside_alt:ro" % ctx.source_dir in execs[2]
    # Every answer used, and recorded as the file holds them
    assert answers.lines == ["1", ""] + fakes.SAMP_EXAMPLE1
    shown = capfd.readouterr().out
    assert "**** Step 3: Calculation\n     Running do_samp.x\n" in shown
    assert ("********************************************\n"
            "    Results are in %s/output\n" % RUN_DIR) in shown


def test_symlinked_mask_ends_in_output(world, monkeypatch):
    # A linked mask: its target copied into output/ too, the link relinked
    w = world
    monkeypatch.setenv("FAKE_SAMP_MASK_LINK", "my_mask")
    ctx, _ = context(w, EXAMPLE1)
    run_all(w, ctx)
    output = w.run / RUN_DIR / "output"
    assert os.readlink(str(output / "objf_1_mask_C")) == "./my_mask"
    assert (output / "my_mask").read_bytes() == (w.run / "my_mask").read_bytes()


def test_pbs_job_gives_same_output(world, tmp_path):
    # The job as a PBS script (not submitted), run with bash: same output/
    import subprocess
    from emu.run.schedulers import PbsScheduler
    w = world
    ctx, _ = context(w, EXAMPLE1)
    sched = PbsScheduler(w.runner, "samp", submit=False, out=lambda m: None)
    run_all(w, ctx, scheduler=sched)
    script = Path(ctx.temp_dir) / "pbs_samp.sh"
    assert subprocess.run(["bash", "-n", str(script)]).returncode == 0
    assert subprocess.run(["bash", str(script)], stdin=subprocess.DEVNULL).returncode == 0
    output = w.run / RUN_DIR / "output"
    assert sorted(p.name for p in output.iterdir()) == sorted(PHASE0_OUTPUT + ["pbs_samp.sh"])
    assert "State sampled from   %s/emu_ref/diags\n" % w.input_dir in (
        output / "samp.info").read_text()


def test_do_samp_failure_stops_before_output(world):
    # do_samp.x fails (no state files): no output/ made
    from emu.run.schedulers import JobFailed
    w = world
    for name in os.listdir(os.path.join(w.input_dir, "emu_ref", "diags")):
        os.remove(os.path.join(w.input_dir, "emu_ref", "diags", name))
    ctx, _ = context(w, EXAMPLE1)
    with pytest.raises(JobFailed):
        run_all(w, ctx)
    assert not (w.run / RUN_DIR / "output").exists()


def test_step3_texts_equal_emu_samp_sh():
    # Step 3's and the end message's echo texts, as emu_samp.sh has them
    text = SCRIPT.read_text()
    tail = text[text.index("# Step 3: Calculation"):]
    shown = [" ".join(shlex.split(line.strip())[1:]) for line in tail.splitlines()
             if line.strip().startswith("echo ") and ">" not in line]
    assert shown == [" "] + samp.STEP3 + [" ", samp.RESULTS_FRAME, "    Results are in $dum",
                                          samp.RESULTS_FRAME, " "]
    # my_commands.sh's lines and the sed, as the script writes them
    assert "echo './do_samp.x /inside_alt'" in tail
    assert "echo 'ln -s ${emu_exe:-${emu_dir}/emu/exe}/do_samp.x .'" in tail
    assert 'sed -i "s| /inside_alt| ${source_dir}|g" samp.info' in tail
