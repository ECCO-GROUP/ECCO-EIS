"""Tests for guided fetch's batch choice (plan Task 10): the questions,
the job script in <input dir>/batch/, personal #PBS lines, the
~/.emu_cred check, and qsub (a fake one on PATH).
"""

import json
import os
import subprocess

import pytest

from emu import cli
from emu.inputs import session, submit
from test_cli_fetch import FILES, _creds, remote  # noqa: F401  (fixture)
from test_cli_guided import answers  # noqa: F401  (fixture)


@pytest.fixture
def pbs_site(tmp_path, monkeypatch):
    """An install with a PBS site (front end pfe) and a fake qsub."""
    home = tmp_path / "emu"
    (home / "bin").mkdir(parents=True)
    (home / "bin" / "emu").write_text("#!/bin/sh\n")
    (home / "bin" / "emu").chmod(0o755)
    inputs_root = tmp_path / "emu_inputs"
    (home / "site.json").write_text(json.dumps({
        "inputs_root": str(inputs_root),
        "batch": {"system": "pbs", "directives": ["-l select=1:ncpus=40:model=cas_ait",
                                                  "-q long"],
                  "walltime": "24:00:00", "front_end": "pfe"}}))
    monkeypatch.setenv("EMU_HOME", str(home))
    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir()
    qsub = bin_dir / "qsub"
    qsub.write_text(f"#!/bin/sh\necho \"$@\" >> {tmp_path}/qsub.log\n"
                    "if [ -n \"$FAKE_QSUB_FAIL\" ]; then echo 'qsub: Unauthorized Request' >&2; "
                    "exit 1; fi\necho 25443584.pbspl1.nas.nasa.gov\n")
    qsub.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
    # A long download outside any session, with screen available
    monkeypatch.setattr(session, "LONG_DOWNLOAD_SECONDS", 0)
    monkeypatch.setattr(session, "current_session", lambda: None)
    monkeypatch.setattr(session, "available_kind", lambda: "screen")

    class Site:
        root = inputs_root / "test-release"
        qsub_log = tmp_path / "qsub.log"
    return Site


@pytest.fixture
def cred_file(private_home, remote):
    path = private_home / ".emu_cred"
    path.write_text(f"setenv EMU_EARTHDATA_USER {remote.username}\n"
                    f"setenv EMU_WEBDAV_PASSWORD {remote.password}\n")
    path.chmod(0o600)
    return path


def _scripts(root):
    return sorted((root / "batch").glob("emu_fetch_*.pbs"))


# ---- the choice ----

def test_no_batch_system_means_no_batch_choice(remote, tmp_path, answers, monkeypatch, capsys):
    monkeypatch.setattr(session, "LONG_DOWNLOAD_SECONDS", 0)
    monkeypatch.setattr(session, "current_session", lambda: None)
    monkeypatch.setattr(session, "available_kind", lambda: "screen")
    answers(str(tmp_path / "in"), "1", "0")
    assert cli.main(["inputs", "fetch"] + _creds(remote)) == 0
    out = capsys.readouterr().out
    assert "1) Start it in a screen session (recommended)" in out
    assert "batch job" not in out


def test_pbs_site_adds_batch_with_screen_still_recommended(remote, pbs_site, answers, capsys):
    answers("", "1", "0")
    assert cli.main(["inputs", "fetch"]) == 0
    out = capsys.readouterr().out
    assert "1) Start it in a screen session (recommended)" in out
    assert "2) Start it here, in this terminal" in out
    assert "3) Run it as a batch job" in out


def test_batch_offered_even_for_a_short_download(remote, pbs_site, answers, monkeypatch, capsys):
    monkeypatch.setattr(session, "LONG_DOWNLOAD_SECONDS", 10**9)
    answers("", "1", "0")
    assert cli.main(["inputs", "fetch"]) == 0
    assert "Run it as a batch job" in capsys.readouterr().out


# ---- the batch questions and the script ----

def test_guided_batch_writes_and_submits(remote, pbs_site, cred_file, answers, private_home,
                                         capsys):
    # dir (default), samp, 3) batch, one personal line, save it, walltime,
    # script path (default), submit
    state = answers("", "1", "3", "-W group_list=g26113", "", "", "", "", "")
    assert cli.main(["inputs", "fetch"]) == 0
    out = capsys.readouterr().out
    assert "A whole node is charged" in out
    assert "#PBS -l select=1:ncpus=40:model=cas_ait    (site setting)" in out
    assert "Saved in ~/.emu/settings.json." in out
    assert "stops cleanly after 1410m" in out
    (script,) = _scripts(pbs_site.root)
    text = script.read_text()
    assert "#PBS -W group_list=g26113" in text and "#PBS -q long" in text
    assert f"#PBS -o {pbs_site.root / 'batch'}/" in text
    assert "--tools samp --release test-release --time-limit 1410m" in text
    assert remote.password not in text
    assert subprocess.run(["bash", "-n", str(script)]).returncode == 0
    assert "Submitted job 25443584.pbspl1.nas.nasa.gov" in out
    assert pbs_site.qsub_log.read_text().strip() == str(script)
    assert json.loads((private_home / ".emu" / "settings.json").read_text()) == {
        "pbs": {"directives": ["-W group_list=g26113"]}}
    assert not any("Earthdata" in p for p in state["prompts"])  # creds came from the file
    assert not any(pbs_site.root.rglob("*.data"))  # nothing downloaded here


def test_saved_personal_lines_are_shown_and_used(remote, pbs_site, cred_file, answers,
                                                 private_home, capsys):
    (private_home / ".emu").mkdir(mode=0o700)
    (private_home / ".emu" / "settings.json").write_text(
        json.dumps({"pbs": {"directives": ["-W group_list=g26113"]}}))
    answers("", "1", "3", "", "", "", "n")
    assert cli.main(["inputs", "fetch"]) == 0
    out = capsys.readouterr().out
    assert "#PBS -W group_list=g26113    (your setting" in out
    assert "#PBS -W group_list=g26113" in _scripts(pbs_site.root)[0].read_text()
    assert "Not submitted. To submit it:" in out and not pbs_site.qsub_log.exists()


def test_lines_not_saved_when_declined(remote, pbs_site, cred_file, answers, private_home):
    answers("", "1", "3", "-W group_list=g1", "", "n", "", "", "n")
    assert cli.main(["inputs", "fetch"]) == 0
    assert "#PBS -W group_list=g1" in _scripts(pbs_site.root)[0].read_text()
    assert not (private_home / ".emu" / "settings.json").exists()


def test_chosen_script_path_and_walltime(remote, pbs_site, cred_file, answers, tmp_path):
    path = tmp_path / "jobs" / "my.pbs"
    answers("", "1", "3", "", "0:20:00", str(path), "n")
    assert cli.main(["inputs", "fetch"]) == 0
    text = path.read_text()
    assert "#PBS -l walltime=0:20:00" in text and "--time-limit 10m" in text
    assert f"#PBS -o {path.parent}/" in text


def test_failing_qsub_is_reported(remote, pbs_site, cred_file, answers, monkeypatch, capsys):
    monkeypatch.setenv("FAKE_QSUB_FAIL", "1")
    answers("", "1", "3", "", "", "", "")
    assert cli.main(["inputs", "fetch"]) == 2
    assert "qsub failed: qsub: Unauthorized Request" in capsys.readouterr().err
    assert _scripts(pbs_site.root)  # the script is kept for a later qsub


# ---- the credential file ----

def test_missing_cred_file_is_offered_and_saved(remote, pbs_site, answers, private_home,
                                                monkeypatch, capsys):
    monkeypatch.delenv("EMU_EARTHDATA_USER", raising=False)
    monkeypatch.delenv("EMU_WEBDAV_PASSWORD", raising=False)
    monkeypatch.setattr(cli, "_can_prompt", lambda: True)
    answers("", "1", "3", remote.username, remote.password, "", "", "", "", "n")
    assert cli.main(["inputs", "fetch"]) == 0
    path = private_home / ".emu_cred"
    assert path.stat().st_mode & 0o777 == 0o600
    assert "reads your credentials from" in capsys.readouterr().out
    assert len(remote.requests) == 1  # the one credential check


def test_declined_cred_file_explains_and_does_not_submit(remote, pbs_site, answers,
                                                         private_home, monkeypatch, capsys):
    monkeypatch.delenv("EMU_EARTHDATA_USER", raising=False)
    monkeypatch.delenv("EMU_WEBDAV_PASSWORD", raising=False)
    monkeypatch.setattr(cli, "_can_prompt", lambda: True)
    answers("", "1", "3", remote.username, remote.password, "n", "", "", "")
    assert cli.main(["inputs", "fetch"]) == 0
    out = capsys.readouterr().out
    assert not (private_home / ".emu_cred").exists()
    assert "The job needs ~/.emu_cred" in out and not pbs_site.qsub_log.exists()


def test_rejected_credentials_stop_before_the_script(remote, pbs_site, answers, monkeypatch,
                                                     capsys):
    monkeypatch.delenv("EMU_EARTHDATA_USER", raising=False)
    monkeypatch.delenv("EMU_WEBDAV_PASSWORD", raising=False)
    monkeypatch.setattr(cli, "_can_prompt", lambda: True)
    answers("", "1", "3", remote.username, "wrong")
    assert cli.main(["inputs", "fetch"]) == 2
    assert not (pbs_site.root / "batch").exists()


def test_cred_file_readable_by_others_is_refused(remote, pbs_site, cred_file, answers, capsys):
    cred_file.chmod(0o644)
    answers("", "1", "3")
    assert cli.main(["inputs", "fetch"]) == 2
    assert "chmod 600" in capsys.readouterr().err


# ---- options only, no terminal ----

def test_options_only(remote, pbs_site, cred_file, monkeypatch, private_home, tmp_path, capsys):
    monkeypatch.setattr(cli, "_interactive", lambda: False)
    path = tmp_path / "job.pbs"
    assert cli.main(["inputs", "fetch", "--all", "--mode", "batch", "--script", str(path),
                     "--pbs-directive", "-W group_list=g26113", "--no-submit"]) == 0
    text = path.read_text()
    assert "#PBS -W group_list=g26113" in text and "--all" in text
    assert "#PBS -l walltime=24:00:00" in text  # the site's
    assert f"qsub {path}" in capsys.readouterr().out
    assert not pbs_site.qsub_log.exists()
    assert not (private_home / ".emu" / "settings.json").exists()  # no --save-settings


def test_options_only_submit_and_save(remote, pbs_site, cred_file, monkeypatch, private_home):
    monkeypatch.setattr(cli, "_interactive", lambda: False)
    assert cli.main(["inputs", "fetch", "--tools", "samp", "--mode", "batch", "--walltime",
                     "2:00:00", "--pbs-directive", "-W group_list=g9", "--save-settings",
                     "--submit"]) == 0
    assert pbs_site.qsub_log.exists()
    assert "g9" in (private_home / ".emu" / "settings.json").read_text()


def test_options_only_without_cred_file_does_not_submit(remote, pbs_site, monkeypatch, capsys):
    monkeypatch.setattr(cli, "_interactive", lambda: False)
    assert cli.main(["inputs", "fetch", "--all", "--mode", "batch", "--submit"]) == 0
    assert "The job needs ~/.emu_cred" in capsys.readouterr().out
    assert not pbs_site.qsub_log.exists()


def test_batch_mode_without_a_batch_site(remote, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "_interactive", lambda: False)
    assert cli.main(["inputs", "fetch", "--dir", str(tmp_path / "in"), "--all",
                     "--mode", "batch"]) == 2
    assert "batch system" in capsys.readouterr().err


def test_existing_script_is_not_overwritten(remote, pbs_site, cred_file, monkeypatch, tmp_path,
                                            capsys):
    monkeypatch.setattr(cli, "_interactive", lambda: False)
    path = tmp_path / "job.pbs"
    path.write_text("mine\n")
    assert cli.main(["inputs", "fetch", "--all", "--mode", "batch", "--script", str(path),
                     "--no-submit"]) == 2
    assert path.read_text() == "mine\n" and "already exists" in capsys.readouterr().err


def test_default_script_path():
    assert submit.default_script_path("/in", now=0).startswith("/in/batch/emu_fetch_")
    assert submit.default_script_path("/in", now=0).endswith(".pbs")


def test_only_the_job_summary_is_shown(remote, pbs_site, cred_file, answers, capsys):
    # The full script goes to the file; the screen shows its #PBS lines,
    # the command it runs, and how to see the rest (user, 2026-12-05)
    # dir, samp, batch, one line, end of lines, don't save, walltime, path, don't submit
    answers("", "1", "3", "-W group_list=g26113", "", "n", "0:20:00", "", "n")
    assert cli.main(["inputs", "fetch"]) == 0
    out = capsys.readouterr().out
    (script,) = _scripts(pbs_site.root)
    assert f"Wrote the job script {script}\n" in out
    for line in ("  #PBS -l walltime=0:20:00", "  #PBS -l select=1:ncpus=40:model=cas_ait",
                 "  #PBS -q long", "  #PBS -W group_list=g26113"):
        assert line in out
    assert ("  runs on a front end (pfe): " in out
            and "emu inputs fetch --dir" in out and "--time-limit 10m" in out)
    assert f"(To see the whole script: cat {script})" in out
    # Not echoed: the fixed #PBS lines, the fallback loop, the end messages
    assert "#PBS -N emu_fetch" not in out and "ssh_opts=" not in out
    assert "Report how it ended" not in out
    # The file still has all of it
    text = script.read_text()
    assert "#PBS -N emu_fetch" in text and "ssh_opts=" in text


def test_summary_without_a_front_end_says_it_runs_on_the_node(remote, pbs_site, cred_file,
                                                              monkeypatch, tmp_path, capsys):
    site_json = pbs_site.root.parent.parent / "emu" / "site.json"
    site = json.loads(site_json.read_text())
    del site["batch"]["front_end"]
    site_json.write_text(json.dumps(site))
    monkeypatch.setattr(cli, "_interactive", lambda: False)
    assert cli.main(["inputs", "fetch", "--all", "--mode", "batch", "--no-submit",
                     "--script", str(tmp_path / "j.pbs")]) == 0
    assert "  runs on the compute node: " in capsys.readouterr().out
