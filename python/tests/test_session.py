"""Tests for running a long download in a screen/tmux session
(emu.inputs.session) and the guided choice that offers it.
"""

import os
import shutil
import subprocess
import time

import pytest

from emu import cli
from emu.inputs import session
from test_cli_fetch import FILES, _creds, remote  # noqa: F401  (fixture)
from test_cli_guided import answers  # noqa: F401  (fixture)


class Done:
    """A stand-in for subprocess.CompletedProcess."""

    def __init__(self, returncode=0, stdout=""):
        self.returncode = returncode
        self.stdout = stdout


# ---- detection ----

def test_current_session():
    assert session.current_session({"STY": "123.x"}) == "screen"
    assert session.current_session({"TMUX": "/tmp/tmux-1/default,1,0"}) == "tmux"
    assert session.current_session({}) is None


def test_available_kind_prefers_screen():
    assert session.available_kind(lambda n: "/usr/bin/" + n) == "screen"
    assert session.available_kind(lambda n: "/usr/bin/tmux" if n == "tmux" else None) == "tmux"
    assert session.available_kind(lambda n: None) is None


def test_estimate_and_format():
    assert session.format_duration(session.estimate_seconds(1121.0e9)) == "about 3 h 54 min"
    assert session.format_duration(10) == "about 1 min"
    assert session.format_duration(12 * 60) == "about 12 min"


def test_session_exists_parses_screen_ls():
    # Real `screen -ls` output from penguin (screen 4.08)
    out = ("There is a screen on:\r\n\t3540201.emu_fetch\t(Detached)\r\n"
           "1 Socket in /run/screen/S-fukumori.\r\n")
    assert session.session_exists("screen", "emu_fetch", run=lambda *a, **k: Done(0, out))
    # emu_fetch_2 must not count as emu_fetch
    out2 = out.replace("emu_fetch\t", "emu_fetch_2\t")
    assert not session.session_exists("screen", "emu_fetch", run=lambda *a, **k: Done(0, out2))
    assert not session.session_exists("screen", "emu_fetch",
                                      run=lambda *a, **k: Done(1, "No Sockets found\r\n"))


def test_free_name_skips_names_in_use():
    in_use = {"emu_fetch", "emu_fetch_2"}

    def run(argv, **kw):
        return Done(0 if argv[-1].lstrip("=") in in_use else 1)
    assert session.free_name("tmux", run=run) == "emu_fetch_3"


def test_instructions_name_the_host():
    lines = session.instructions("screen", "emu_fetch", "pfe25", "emu inputs status --dir /d")
    assert "Ctrl-A, then d" in lines[0]
    assert "log in to pfe25, then  screen -r emu_fetch" in lines[1]
    assert lines[2].endswith("emu inputs status --dir /d")
    tmux = session.instructions("tmux", "emu_fetch", "h", "s")
    assert "Ctrl-B, then d" in tmux[0] and "tmux attach -t emu_fetch" in tmux[1]


# ---- the script the session runs ----

def _run_script(tmp_path, command, enter="\n"):
    cred_dir = session.write_credentials(("me", "pa ss'word"), "EMU_EARTHDATA_USER",
                                         "EMU_WEBDAV_PASSWORD")
    script = session.inner_script(cred_dir, command, "screen", ["line one", "line two"],
                                  "emu inputs fetch --dir /d --all")
    result = subprocess.run(["sh", "-c", script], input=enter, capture_output=True, text=True)
    return cred_dir, result


def test_credentials_file_is_private(tmp_path):
    cred_dir = session.write_credentials(("u", "p"), "A", "B")
    try:
        assert os.stat(cred_dir).st_mode & 0o777 == 0o700
        assert os.stat(os.path.join(cred_dir, "credentials")).st_mode & 0o777 == 0o600
    finally:
        shutil.rmtree(cred_dir)


def test_script_passes_credentials_and_deletes_them(tmp_path):
    command = ["sh", "-c", 'echo "user=$EMU_EARTHDATA_USER pass=$EMU_WEBDAV_PASSWORD"']
    cred_dir, result = _run_script(tmp_path, command)
    assert not os.path.exists(cred_dir)
    assert "user=me pass=pa ss'word" in result.stdout
    assert "line one" in result.stdout and "line two" in result.stdout
    assert "Download finished." in result.stdout
    assert "Press Enter to close this screen session" in result.stdout
    assert result.returncode == 0


def test_script_reports_an_unfinished_download(tmp_path):
    _, result = _run_script(tmp_path, ["sh", "-c", "exit 1"])
    assert "Download not finished (exit status 1)" in result.stdout
    assert "emu inputs fetch --dir /d --all" in result.stdout
    assert result.returncode == 1


def test_log_start_notes_how_to_reattach(tmp_path):
    session.log_start(str(tmp_path / "in"), "screen", "emu_fetch", "pfe25", "fetch_progress.log")
    text = (tmp_path / "in" / "fetch_progress.log").read_text()
    assert "started in screen session emu_fetch on pfe25" in text
    assert "log in to pfe25, then screen -r emu_fetch" in text


@pytest.mark.skipif(shutil.which("screen") is None, reason="screen not installed")
def test_script_in_a_real_screen_session(tmp_path):
    # Run the script detached in a real screen, wait for its command to
    # finish, then press Enter in it: the session closes by itself
    name = f"emu_test_{os.getpid()}"
    marker = tmp_path / "ran"
    cred_dir = session.write_credentials(("me", "pw"), "EMU_EARTHDATA_USER",
                                         "EMU_WEBDAV_PASSWORD")
    script = session.inner_script(
        cred_dir, ["sh", "-c", f'echo "$EMU_EARTHDATA_USER" > {marker}'], "screen",
        ["hello"], "rerun")
    subprocess.run(["screen", "-dmS", name, "sh", "-c", script], check=True)
    try:
        for _ in range(100):
            if marker.exists():
                break
            time.sleep(0.05)
        assert marker.read_text().strip() == "me"
        assert not os.path.exists(cred_dir)
        assert session.session_exists("screen", name)  # waiting for Enter
        subprocess.run(["screen", "-S", name, "-X", "stuff", "\n"], check=True)
        for _ in range(100):
            if not session.session_exists("screen", name):
                break
            time.sleep(0.05)
        assert not session.session_exists("screen", name)
    finally:
        subprocess.run(["screen", "-S", name, "-X", "quit"], capture_output=True)


def test_start_runs_the_session_attached(monkeypatch):
    calls = []

    def run(argv, **kw):
        calls.append(argv)
        return Done(0, "")  # the -ls/has-session check finds nothing: it ended
    assert session.start("screen", "emu_fetch", "echo hi", run=run) is False
    assert calls[0] == ["screen", "-S", "emu_fetch", "sh", "-c", "echo hi"]
    calls.clear()
    session.start("tmux", "emu_fetch", "echo hi", run=lambda a, **k: calls.append(a) or Done(1))
    assert calls[0] == ["tmux", "new-session", "-s", "emu_fetch", "sh", "-c", "echo hi"]


# ---- the guided choice ----

@pytest.fixture
def long_download(monkeypatch):
    """Make the test download count as long, outside any session, with
    screen installed; record session starts instead of running them.
    """
    monkeypatch.setattr(session, "LONG_DOWNLOAD_SECONDS", 0)
    monkeypatch.setattr(session, "current_session", lambda: None)
    monkeypatch.setattr(session, "available_kind", lambda: "screen")
    monkeypatch.setattr(session, "free_name", lambda kind: "emu_fetch")
    monkeypatch.setattr(session, "hostname", lambda: "pfe25")
    started = []

    def fake_start(kind, name, script):
        started.append((kind, name, script))
        return True  # the user detached
    monkeypatch.setattr(session, "start", fake_start)
    return started


def test_short_download_just_confirms(remote, tmp_path, answers, capsys):
    root = tmp_path / "inputs"
    state = answers(str(root), "1", "")
    assert cli.main(["inputs", "fetch"] + _creds(remote)) == 0
    assert state["prompts"][-1].startswith("Start downloading now?")
    out = capsys.readouterr().out
    assert "Still to download:" in out
    assert f"emu inputs status --dir {root} --tools samp" in out


def test_long_download_offers_a_session(remote, tmp_path, answers, long_download, capsys):
    root = tmp_path / "inputs"
    answers(str(root), "1", "")  # dir, samp, Enter = 1) session
    assert cli.main(["inputs", "fetch"] + _creds(remote)) == 0
    out = capsys.readouterr().out
    assert "1) Start it in a screen session (recommended)" in out
    assert "Starting the download in screen session emu_fetch on pfe25" in out
    assert "log in to pfe25, then  screen -r emu_fetch" in out
    assert "Detached. The download continues" in out
    # The session runs the same fetch with every answer as an option; the
    # password is not in the script (it's in the deleted credentials file)
    kind, name, script = long_download[0]
    assert (kind, name) == ("screen", "emu_fetch")
    assert f"--dir {root} --tools samp" in script and remote.password not in script
    assert "started in screen session emu_fetch on pfe25" in (root / "fetch_progress.log").read_text()
    assert not any(root.rglob("*.data"))  # nothing downloaded in this process


def test_long_download_can_run_here(remote, tmp_path, answers, long_download):
    root = tmp_path / "inputs"
    answers(str(root), "1", "2")
    assert cli.main(["inputs", "fetch"] + _creds(remote)) == 0
    assert long_download == []
    assert (root / "emu_ref" / "XC.data").exists()


def test_long_download_not_started(remote, tmp_path, answers, long_download, capsys):
    root = tmp_path / "inputs"
    answers(str(root), "1", "x", "0")  # an invalid answer is asked again
    assert cli.main(["inputs", "fetch"] + _creds(remote)) == 0
    out = capsys.readouterr().out
    assert "Please enter 1, 2 or 0." in out and "Not started" in out
    assert long_download == [] and remote.requests == []


def test_inside_a_session_just_confirms(remote, tmp_path, answers, long_download, monkeypatch,
                                        capsys):
    monkeypatch.setattr(session, "current_session", lambda: "screen")
    root = tmp_path / "inputs"
    state = answers(str(root), "1", "")
    assert cli.main(["inputs", "fetch"] + _creds(remote)) == 0
    assert state["prompts"][-1].startswith("Start downloading now?")
    assert "You are in a screen session" in capsys.readouterr().out
    assert long_download == []


def test_no_screen_or_tmux_suggests_nohup(remote, tmp_path, answers, long_download, monkeypatch,
                                          capsys):
    monkeypatch.setattr(session, "available_kind", lambda: None)
    root = tmp_path / "inputs"
    answers(str(root), "1", "n")
    assert cli.main(["inputs", "fetch"] + _creds(remote)) == 0
    out = capsys.readouterr().out
    assert "neither screen nor tmux" in out and "nohup emu inputs fetch" in out


def test_already_downloaded_files_are_not_counted(remote, tmp_path, answers, long_download,
                                                  capsys):
    root = tmp_path / "inputs"
    assert cli.main(["inputs", "fetch", "--dir", str(root), "--all"] + _creds(remote)) == 0
    capsys.readouterr()
    answers(str(root), "1", "0")
    cli.main(["inputs", "fetch"] + _creds(remote))
    assert "Still to download: 0.0 GB" in capsys.readouterr().out


def test_options_only_never_offer_a_session(remote, tmp_path, answers, long_download):
    state = answers()
    assert cli.main(["inputs", "fetch", "--dir", str(tmp_path / "in"), "--all"]
                    + _creds(remote)) == 0
    assert state["prompts"] == [] and long_download == []
