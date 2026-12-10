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
from pathlib import Path

import pytest

from emu.run.answers import Answers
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
