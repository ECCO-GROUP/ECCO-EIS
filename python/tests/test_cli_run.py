"""Tests of `emu run samp` (emu.cli): it needs an install with a runner
and a tools image; takes --answers, --input-dir, --scheduler, --walltime
and --no-submit; holds emu.lock (created exclusively, holding emu.sh's
"Sampling Tool") while it runs and removes it however the run ends;
refuses EMU's own directories, naming which; and saves the answers in
the run's temp/ (or ./emu_answers.txt.partial). Only fakes are run.
"""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

import fakes
from emu import __version__, cli
from emu.tools import samp

REPO = Path(__file__).resolve().parents[2]
RELEASE = "v4r4-llc90-flux"
RUN_DIR = "emu_samp_m_2_45_585_1"
PHASE0_OUTPUT = ["data.ecco", "objf_1_mask_C", "samp.info", "samp.out_4", "samp.step_4",
                 "samp.txt"]
HEADER = "# emu answers v1 tool=samp emu=%s release=%s" % (__version__, RELEASE)


@pytest.fixture
def install(tmp_path, monkeypatch):
    """An EMU install (EMU_HOME) whose site has the singularity runner,
    a fake tools image and an inputs root holding the release's fake
    inputs; its ECCO-EIS/emu holds 1.2a's setup_samp.sh and
    data.ecco_adj. The fake singularity is first on PATH and the current
    directory is an empty run parent.
    """
    prefix = tmp_path / "prefix"
    emu_dir = prefix / "ECCO-EIS" / "emu"
    emu_dir.mkdir(parents=True)
    shutil.copy(str(REPO / "emu" / "setup_samp.sh"), str(emu_dir / "setup_samp.sh"))
    shutil.copyfile(str(REPO / "emu" / "data.ecco_adj"), str(emu_dir / "data.ecco_adj"))
    # The images and inputs, outside the prefix
    image = fakes.make_tools_image(tmp_path / "images")
    inputs_root = tmp_path / "inputs"
    fakes.make_inputs(inputs_root / RELEASE)
    site = {"inputs_root": str(inputs_root), "runner": "singularity",
            "images": {"tools": str(image), "mitgcm": str(tmp_path / "images" / "m.sif")}}
    (prefix / "site.json").write_text(json.dumps(site))
    monkeypatch.setenv("EMU_HOME", str(prefix))
    # The fake singularity on PATH, logging its execs
    bin_dir = tmp_path / "bin"
    fakes.install_singularity(bin_dir)
    log = tmp_path / "exec.log"
    for key, value in fakes.fake_env(bin_dir, log).items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("emu_exe", raising=False)
    # The run parent, as the current directory
    run = tmp_path / "run"
    run.mkdir()
    monkeypatch.chdir(str(run))

    class Install:
        pass
    i = Install()
    i.prefix, i.emu_dir, i.image, i.run, i.log, i.tmp = prefix, emu_dir, image, run, log, tmp_path
    i.input_dir = str(inputs_root / RELEASE)
    i.site = site
    return i


def write_site(i, **changes):
    """Rewrite the install's site.json with changes (None removes a key)."""
    site = dict(i.site, **changes)
    site = {k: v for k, v in site.items() if v is not None}
    (i.prefix / "site.json").write_text(json.dumps(site))


def example1(i):
    """`emu run samp --answers <example 1>`; the exit code."""
    return cli.main(["run", "samp", "--answers", samp.EXAMPLE1_ANSWERS])


# --- an install with a runner and images is needed ---

def test_needs_an_install(install, monkeypatch, capsys):
    monkeypatch.delenv("EMU_HOME")
    assert example1(install) == 2
    err = capsys.readouterr().err
    assert "needs an EMU install" in err and "emu setup" in err
    assert not (install.run / "emu.lock").exists()


def test_needs_a_runner(install, capsys):
    write_site(install, runner=None)
    assert example1(install) == 2
    err = capsys.readouterr().err
    assert "runner" in err and "emu setup --runner singularity" in err
    assert os.listdir(str(install.run)) == []


def test_needs_a_tools_image(install, capsys):
    write_site(install, images={"mitgcm": install.site["images"]["mitgcm"]})
    assert example1(install) == 2
    err = capsys.readouterr().err
    assert "tools image" in err and "--tools-image" in err


def test_missing_tools_image_file(install, capsys):
    os.remove(str(install.image))
    assert example1(install) == 2
    assert str(install.image) in capsys.readouterr().err


def test_wrong_tools_image_label(install, capsys):
    # The image's labels are checked when it is used
    Path(str(install.image) + ".labels").write_text(
        "org.ecco.emu.image: mitgcm\norg.ecco.emu.release: v4r4-llc90-flux\n")
    assert example1(install) == 2
    assert "not an EMU tools image" in capsys.readouterr().err


# --- the run ---

def test_example1_answers_run(install, capsys):
    i = install
    assert example1(i) == 0
    run_dir = i.run / RUN_DIR
    assert sorted(p.name for p in (run_dir / "output").iterdir()) == PHASE0_OUTPUT
    # The default input dir is <inputs_root>/<release>, the string as given
    info = (run_dir / "output" / "samp.info").read_text()
    assert "State sampled from   %s/emu_ref/diags\n" % i.input_dir in info
    # The answers saved in temp/, as the file held them
    saved = (run_dir / "temp" / "emu_answers.txt").read_text()
    assert saved == Path(samp.EXAMPLE1_ANSWERS).read_text().replace(
        "emu=0.1.0", "emu=" + __version__)
    # The lock is gone; nothing else left in the run parent but 1.2a's files
    assert sorted(os.listdir(str(i.run))) == [
        "data.ecco_adj", RUN_DIR, "objf_1_mask_T", "objf_mask_T", "samp.x"]
    out = capsys.readouterr().out
    # PUBLICDIR in samp's texts: the install's EMU directory
    assert " See %s/README_samp " % i.emu_dir in out
    assert "emu_answers.txt" in out
    # The EMU dir bound is the install's own ECCO-EIS/emu
    assert "%s:/ecco/emu:ro" % i.emu_dir in i.log.read_text()


def test_input_dir_used_as_given(install):
    # --input-dir through a symlink: the string is not resolved
    i = install
    link = i.tmp / "linked_inputs"
    os.symlink(i.input_dir, str(link))
    assert cli.main(["run", "samp", "--answers", samp.EXAMPLE1_ANSWERS,
                     "--input-dir", str(link)]) == 0
    info = (i.run / RUN_DIR / "output" / "samp.info").read_text()
    assert "State sampled from   %s/emu_ref/diags\n" % link in info
    assert "%s:/emu_input_dir:ro" % link in i.log.read_text()


def test_relative_input_dir_made_absolute(install):
    # A relative --input-dir works in the job steps too (they run in
    # <run dir>/temp): it is made absolute, links not resolved
    i = install
    link = i.tmp / "linked_inputs"
    os.symlink(i.input_dir, str(link))
    relative = os.path.relpath(str(link), str(i.run))
    assert relative.startswith("..")
    assert cli.main(["run", "samp", "--answers", samp.EXAMPLE1_ANSWERS,
                     "--input-dir", relative]) == 0
    output = i.run / RUN_DIR / "output"
    assert sorted(p.name for p in output.iterdir()) == PHASE0_OUTPUT
    info = (output / "samp.info").read_text()
    assert "State sampled from   %s/emu_ref/diags\n" % link in info
    log = i.log.read_text()
    assert "%s:/emu_input_dir:ro" % link in log and relative + ":" not in log


def test_input_dir_without_emu_ref(install, capsys):
    # samp's own abort (1.2a's message), status 1; no answers yet, so no .partial
    i = install
    empty = i.tmp / "empty_inputs"
    empty.mkdir()
    assert cli.main(["run", "samp", "--answers", samp.EXAMPLE1_ANSWERS,
                     "--input-dir", str(empty)]) == 1
    out = capsys.readouterr().out
    assert "ABORT: EMU Input for Sampling Tool not found;" in out
    assert "Run %s/emu_input_setup.sh" % i.emu_dir in out
    assert "emu inputs fetch --tools samp --dir %s" % empty in out
    assert not (i.run / "emu_answers.txt.partial").exists()
    assert not (i.run / "emu.lock").exists()


def test_terminal_answers_recorded(install, monkeypatch):
    # Without --answers the answers are read from stdin, and recorded
    i = install
    lines = ["1", ""] + fakes.SAMP_EXAMPLE1
    read, write = os.pipe()
    os.write(write, ("\n".join(lines) + "\n").encode())
    os.close(write)
    monkeypatch.setattr("sys.stdin", os.fdopen(read))
    assert cli.main(["run", "samp"]) == 0
    saved = (i.run / RUN_DIR / "temp" / "emu_answers.txt").read_text().splitlines()
    assert saved == [HEADER] + lines


def test_answers_file_for_another_tool(install, capsys):
    i = install
    bad = i.tmp / "fgrd.txt"
    bad.write_text("# emu answers v1 tool=fgrd emu=%s release=%s\n1\n" % (__version__, RELEASE))
    assert cli.main(["run", "samp", "--answers", str(bad)]) == 2
    assert "tool=fgrd" in capsys.readouterr().err
    assert os.listdir(str(i.run)) == []


def test_short_answers_file(install, capsys):
    # Out of lines at a Python prompt: the run fails, answers kept as .partial
    i = install
    short = i.tmp / "short.txt"
    short.write_text(HEADER + "\n1\n")
    assert cli.main(["run", "samp", "--answers", str(short)]) == 1
    assert "too short" in capsys.readouterr().err
    assert (i.run / "emu_answers.txt.partial").read_text().splitlines() == [HEADER, "1"]


def test_samp_x_failure_saves_answers_in_run_dir(install, capsys):
    # samp.x runs out of answers: status 1, the hint, answers in .partial
    i = install
    short = i.tmp / "short.txt"
    short.write_text(HEADER + "\n1\n\nm\n2\n")
    assert cli.main(["run", "samp", "--answers", str(short)]) == 1
    assert "answers file may be too short" in capsys.readouterr().err
    assert (i.run / "emu_answers.txt.partial").exists()


def test_job_failure_exit_1(install, capsys):
    # do_samp.x fails (no state files): status 1, answers in temp/
    i = install
    diags = os.path.join(i.input_dir, "emu_ref", "diags")
    for name in os.listdir(diags):
        os.remove(os.path.join(diags, name))
    assert example1(i) == 1
    assert "calculation failed" in capsys.readouterr().err
    assert (i.run / RUN_DIR / "temp" / "emu_answers.txt").exists()
    assert not (i.run / "emu.lock").exists()


# --- schedulers ---

def test_samp_has_no_batch_job(install, capsys):
    # As in 1.2a, samp runs here: --scheduler pbs is refused before anything is written
    write_site(install, batch={"system": "pbs"})
    assert cli.main(["run", "samp", "--answers", samp.EXAMPLE1_ANSWERS,
                     "--scheduler", "pbs"]) == 2
    assert "samp has no batch job" in capsys.readouterr().err
    assert os.listdir(str(install.run)) == []


@pytest.fixture
def batch_samp(monkeypatch):
    """samp treated as a tool with a batch job, so the PBS path of
    `emu run` (used by the later tools) can be tested with it.
    """
    monkeypatch.setattr(samp, "BATCH", True)


@pytest.fixture
def qsub(install, batch_samp, monkeypatch):
    """The fake qsub first on PATH; its log file (samp given a batch job)."""
    bin_dir = install.tmp / "qsub_bin"
    fakes.install_qsub(bin_dir)
    monkeypatch.setenv("PATH", "%s%s%s" % (bin_dir, os.pathsep, os.environ["PATH"]))
    log = install.tmp / "qsub.log"
    monkeypatch.setenv("FAKE_QSUB_LOG", str(log))
    monkeypatch.delenv("FAKE_QSUB_FAIL", raising=False)
    return log


def test_pbs_no_submit(install, qsub, capsys):
    i = install
    write_site(i, batch={"system": "pbs", "directives": ["-q devel"], "walltime": "02:00:00"})
    assert cli.main(["run", "samp", "--answers", samp.EXAMPLE1_ANSWERS, "--scheduler", "pbs",
                     "--walltime", "00:10:00", "--no-submit"]) == 0
    temp = i.run / RUN_DIR / "temp"
    script = temp / "pbs_samp.sh"
    text = script.read_text()
    assert "#PBS -l walltime=00:10:00" in text and "#PBS -q devel" in text
    assert not qsub.exists()
    out = capsys.readouterr().out
    assert "qsub %s" % script in out
    assert (temp / "emu_answers.txt").exists()
    assert not (i.run / "emu.lock").exists()
    # The script, run with bash as the job would, gives the output
    assert subprocess.run(["bash", str(script)], stdin=subprocess.DEVNULL).returncode == 0
    assert sorted(os.listdir(str(i.run / RUN_DIR / "output"))) == sorted(
        PHASE0_OUTPUT + ["pbs_samp.sh"])


def test_pbs_submit(install, qsub, capsys):
    i = install
    write_site(i, batch={"system": "pbs", "walltime": "02:00:00"})
    assert cli.main(["run", "samp", "--answers", samp.EXAMPLE1_ANSWERS,
                     "--scheduler", "pbs"]) == 0
    temp = i.run / RUN_DIR / "temp"
    assert qsub.read_text() == "cwd=%s %s\n" % (temp, temp / "pbs_samp.sh")
    assert "25443584.pbspl1.nas.nasa.gov" in capsys.readouterr().out
    # The site's walltime is used when none is given
    assert "#PBS -l walltime=02:00:00" in (temp / "pbs_samp.sh").read_text()


def test_pbs_qsub_failure(install, qsub, monkeypatch, capsys):
    write_site(install, batch={"system": "pbs"})
    monkeypatch.setenv("FAKE_QSUB_FAIL", "1")
    assert cli.main(["run", "samp", "--answers", samp.EXAMPLE1_ANSWERS,
                     "--scheduler", "pbs"]) == 2
    assert "Unauthorized" in capsys.readouterr().err
    assert not (install.run / "emu.lock").exists()


def test_pbs_needs_a_batch_site(install, qsub, capsys):
    # As `emu inputs fetch --mode batch`: the site must have PBS
    assert cli.main(["run", "samp", "--answers", samp.EXAMPLE1_ANSWERS,
                     "--scheduler", "pbs"]) == 2
    assert "emu setup --batch pbs" in capsys.readouterr().err
    assert os.listdir(str(install.run)) == []


def test_bad_walltime_refused_before_running(install, batch_samp, capsys):
    write_site(install, batch={"system": "pbs"})
    assert cli.main(["run", "samp", "--answers", samp.EXAMPLE1_ANSWERS, "--scheduler", "pbs",
                     "--walltime", "10 minutes"]) == 2
    assert "HH:MM:SS" in capsys.readouterr().err
    assert os.listdir(str(install.run)) == []


@pytest.mark.parametrize("option", [["--walltime", "00:10:00"], ["--no-submit"]])
def test_pbs_options_need_pbs(install, option, capsys):
    assert cli.main(["run", "samp", "--answers", samp.EXAMPLE1_ANSWERS] + option) == 2
    assert "--scheduler pbs" in capsys.readouterr().err
    assert os.listdir(str(install.run)) == []


def test_unknown_scheduler(install):
    with pytest.raises(SystemExit) as caught:
        cli.main(["run", "samp", "--scheduler", "slurm"])
    assert caught.value.code == 2


# --- emu.lock ---

def test_lock_held_during_run(install, monkeypatch):
    # emu.lock exists while the steps run, holding emu.sh's tool name
    i = install
    seen = []
    original = samp.setup

    def watching(ctx):
        seen.append((i.run / "emu.lock").read_text())
        original(ctx)
    monkeypatch.setattr(samp, "setup", watching)
    assert example1(i) == 0
    assert seen == ["Sampling Tool\n"]
    assert not (i.run / "emu.lock").exists()


def test_lock_present_refused(install, capsys):
    # Another run (emu.sh or emu run) here: refused as emu.sh does, lock kept
    i = install
    (i.run / "emu.lock").write_text("Adjoint Tool\n")
    assert example1(i) == 2
    out = capsys.readouterr()
    assert "EMU Adjoint Tool is already running in this directory." in out.err
    assert (i.run / "emu.lock").read_text() == "Adjoint Tool\n"
    assert sorted(os.listdir(str(i.run))) == ["emu.lock"]


def test_lock_created_exclusively(install, monkeypatch):
    # The lock is opened with O_CREAT|O_EXCL
    flags = []
    real_open = os.open

    def recording(path, flag, *rest):
        if os.path.basename(str(path)) == "emu.lock":
            flags.append(flag)
        return real_open(path, flag, *rest)
    monkeypatch.setattr(os, "open", recording)
    assert example1(install) == 0
    assert flags and all(f & os.O_CREAT and f & os.O_EXCL for f in flags)


def test_lock_removed_after_ctrl_c(install, monkeypatch, capsys):
    i = install

    def interrupted(ctx):
        raise KeyboardInterrupt
    monkeypatch.setattr(samp, "run_samp_x", interrupted)
    assert example1(i) == 1
    assert "interrupted" in capsys.readouterr().err
    assert not (i.run / "emu.lock").exists()
    assert (i.run / "emu_answers.txt.partial").read_text().splitlines() == [HEADER, "1", ""]


def test_lock_removed_after_unexpected_error(install, monkeypatch):
    i = install

    def broken(ctx):
        raise RuntimeError("boom")
    monkeypatch.setattr(samp, "move_to_temp", broken)
    with pytest.raises(RuntimeError):
        example1(i)
    assert not (i.run / "emu.lock").exists()


# --- refused directories ---

def test_refuses_install_prefix_and_below(install, monkeypatch, capsys):
    i = install
    for where in (i.prefix, i.emu_dir):
        monkeypatch.chdir(str(where))
        assert example1(i) == 2
        err = capsys.readouterr().err
        assert "EMU's install directory" in err and str(i.prefix) in err
        assert not (where / "emu.lock").exists()


def test_refuses_input_dir(install, monkeypatch, capsys):
    i = install
    monkeypatch.chdir(i.input_dir)
    assert example1(i) == 2
    err = capsys.readouterr().err
    assert "the input directory" in err and i.input_dir in err
    assert not os.path.exists(os.path.join(i.input_dir, "emu.lock"))


def test_refuses_images_dir(install, monkeypatch, capsys):
    i = install
    monkeypatch.chdir(str(i.image.parent))
    assert example1(i) == 2
    err = capsys.readouterr().err
    assert "the images' directory" in err and str(i.image.parent) in err


# --- review fixes: #PBS lines, early PBS checks, errors, .partial ---

def test_pbs_directive_option_used_and_saved(install, qsub, private_home, capsys):
    # --pbs-directive adds the user's lines; --save-settings keeps them
    i = install
    write_site(i, batch={"system": "pbs", "directives": ["-q devel"]})
    assert cli.main(["run", "samp", "--answers", samp.EXAMPLE1_ANSWERS, "--scheduler", "pbs",
                     "--no-submit", "--pbs-directive", "-W group_list=g26113",
                     "--pbs-directive", "-q devel", "--save-settings"]) == 0
    text = (i.run / RUN_DIR / "temp" / "pbs_samp.sh").read_text()
    assert "#PBS -q devel\n#PBS -W group_list=g26113\n" in text
    assert text.count("-q devel") == 1
    saved = json.loads((private_home / ".emu" / "settings.json").read_text())
    assert saved == {"pbs": {"directives": ["-W group_list=g26113", "-q devel"]}}


def test_pbs_directive_not_saved_without_save_settings(install, qsub, private_home):
    i = install
    write_site(i, batch={"system": "pbs"})
    assert cli.main(["run", "samp", "--answers", samp.EXAMPLE1_ANSWERS, "--scheduler", "pbs",
                     "--no-submit", "--pbs-directive", "-W group_list=g1"]) == 0
    assert "#PBS -W group_list=g1\n" in (i.run / RUN_DIR / "temp" / "pbs_samp.sh").read_text()
    assert not (private_home / ".emu").exists()


def test_pbs_lines_asked_at_a_terminal(install, qsub, private_home, monkeypatch, capsys):
    # Guided (a terminal, no --answers, no --pbs-directive): asked as
    # `emu inputs fetch` asks for its batch job, before samp's questions
    i = install
    write_site(i, batch={"system": "pbs"})
    monkeypatch.setattr(cli, "_interactive", lambda: True)
    asked = []
    replies = iter(["-W group_list=g7", "", "y"])
    monkeypatch.setattr("builtins.input", lambda prompt: asked.append(prompt) or next(replies))
    lines = ["1", ""] + fakes.SAMP_EXAMPLE1
    read, write = os.pipe()
    os.write(write, ("\n".join(lines) + "\n").encode())
    os.close(write)
    monkeypatch.setattr("sys.stdin", os.fdopen(read))
    assert cli.main(["run", "samp", "--scheduler", "pbs", "--no-submit"]) == 0
    assert asked[0] == "#PBS line > " and len(asked) == 3
    assert "#PBS -W group_list=g7\n" in (i.run / RUN_DIR / "temp" / "pbs_samp.sh").read_text()
    assert json.loads((private_home / ".emu" / "settings.json").read_text()) == {
        "pbs": {"directives": ["-W group_list=g7"]}}
    # The #PBS answers are not samp's: not in the answers record
    saved = (i.run / RUN_DIR / "temp" / "emu_answers.txt").read_text().splitlines()
    assert saved == [HEADER] + lines


@pytest.mark.parametrize("option", [["--pbs-directive", "-q x"], ["--save-settings"]])
def test_pbs_line_options_need_pbs(install, option, capsys):
    assert cli.main(["run", "samp", "--answers", samp.EXAMPLE1_ANSWERS] + option) == 2
    assert "--scheduler pbs" in capsys.readouterr().err
    assert os.listdir(str(install.run)) == []


def test_pbs_no_qsub_refused_before_running(install, batch_samp, monkeypatch, capsys):
    # No qsub on PATH: refused before any question or file
    i = install
    write_site(i, batch={"system": "pbs"})
    tools = i.tmp / "only_tools"
    tools.mkdir()
    for name in ("bash", "cat", "basename"):
        os.symlink(shutil.which(name), str(tools / name))
    monkeypatch.setenv("PATH", "%s%s%s" % (i.tmp / "bin", os.pathsep, tools))
    assert cli.main(["run", "samp", "--answers", samp.EXAMPLE1_ANSWERS,
                     "--scheduler", "pbs"]) == 2
    assert "qsub was not found" in capsys.readouterr().err
    assert os.listdir(str(i.run)) == []


def test_pbs_space_in_cwd_refused_before_running(install, qsub, monkeypatch, capsys):
    i = install
    write_site(i, batch={"system": "pbs"})
    spaced = i.tmp / "a b"
    spaced.mkdir()
    monkeypatch.chdir(str(spaced))
    assert cli.main(["run", "samp", "--answers", samp.EXAMPLE1_ANSWERS, "--scheduler", "pbs",
                     "--no-submit"]) == 2
    assert "spaces" in capsys.readouterr().err
    assert os.listdir(str(spaced)) == []


def test_ctrl_c_before_the_lock(install, monkeypatch, capsys):
    # Ctrl-C while the image is checked: a message, no traceback, nothing written
    i = install

    def interrupted(*args):
        raise KeyboardInterrupt
    monkeypatch.setattr(cli, "check_image", interrupted)
    assert example1(i) == 2
    assert "stopped; nothing was run" in capsys.readouterr().err
    assert os.listdir(str(i.run)) == []


def test_os_error_during_run_is_one_line(install, monkeypatch, capsys):
    # A file that can't be written (or moved, or run): exit 1, one line,
    # lock removed, answers kept
    i = install

    def unwritable(ctx):
        raise PermissionError(13, "Permission denied", os.path.join(ctx.cwd, "samp.info"))
    monkeypatch.setattr(samp, "move_to_temp", unwritable)
    assert example1(i) == 1
    err = capsys.readouterr().err
    assert "samp.info: Permission denied" in err and "Traceback" not in err
    assert not (i.run / "emu.lock").exists()
    assert (i.run / "emu_answers.txt.partial").exists()


def test_no_singularity_on_path_is_one_line(install, monkeypatch, capsys):
    # singularity gone after the image check: Popen's error, one line
    i = install
    monkeypatch.setattr(cli, "check_image", lambda path, kind, releases: path)
    monkeypatch.setattr(cli.SingularityRunner, "from_install",
                        classmethod(lambda cls, input_dir: cls(str(i.emu_dir), input_dir,
                                                               singularity=str(i.tmp / "none"))))
    assert example1(i) == 1
    err = capsys.readouterr().err
    assert "No such file or directory" in err and "Traceback" not in err
    assert not (i.run / "emu.lock").exists()


def test_no_partial_without_answers(install, capsys):
    # A run that stops before any answer writes no .partial (an earlier
    # one is kept)
    i = install
    empty = i.tmp / "empty_inputs"
    empty.mkdir()
    (i.run / "emu_answers.txt.partial").write_text(HEADER + "\n1\n")
    assert cli.main(["run", "samp", "--answers", samp.EXAMPLE1_ANSWERS,
                     "--input-dir", str(empty)]) == 1
    assert (i.run / "emu_answers.txt.partial").read_text() == HEADER + "\n1\n"
    assert "answers given are in" not in capsys.readouterr().err


def test_ctrl_c_while_samp_x_reads_the_terminal(install, monkeypatch, capsys):
    # samp.x fed from the terminal; Ctrl-C during it: samp.x is stopped,
    # the lines sent so far are in the .partial, the lock is gone
    import signal
    import threading
    import time
    i = install
    read, write = os.pipe()
    typed = os.fdopen(write, "w")
    monkeypatch.setattr("sys.stdin", os.fdopen(read))
    for line in ["1", "", "m", "2"]:
        typed.write(line + "\n")
    typed.flush()
    partial = i.run / "emu_answers.txt.partial"

    def ctrl_c():
        # Once samp.x has taken the two lines (it waits for the third), Ctrl-C
        deadline = time.time() + 30
        while time.time() < deadline and not (i.run / "samp.x").exists():
            time.sleep(0.05)
        time.sleep(1.0)
        os.kill(os.getpid(), signal.SIGINT)
    thread = threading.Thread(target=ctrl_c, daemon=True)
    thread.start()
    assert cli.main(["run", "samp"]) == 1
    thread.join(timeout=30)
    typed.close()
    assert "interrupted" in capsys.readouterr().err
    assert partial.read_text().splitlines() == [HEADER, "1", "", "m", "2"]
    assert not (i.run / "emu.lock").exists()
