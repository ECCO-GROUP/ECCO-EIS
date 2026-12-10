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
        "Run /pub/emu/emu_input_setup.sh", "to download emu_ref."]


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
                        on_sent=None: calls.append((image, commands, cwd, alt)) or 0)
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
