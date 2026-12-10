"""Acceptance checks for the shared install (plan Task 11): EMU writes
nothing to a home directory except the two personal files, and only
when the user agrees; and a development checkout without an install
behaves as it did before the install existed.
"""

import json
import os
import subprocess
import sys

import pytest

from emu import cli
from test_cli_fetch import FILES, _creds, remote  # noqa: F401  (fixture)
from test_cli_guided import answers  # noqa: F401  (fixture)

PYTHON = sys.executable


def _tree(path):
    """Every path under path, with its size and mtime (to prove nothing changed)."""
    return {str(p): (p.stat().st_size, p.stat().st_mtime_ns) for p in path.rglob("*")}


@pytest.fixture
def read_only_home(private_home):
    """HOME that can't be written: any write there fails loudly."""
    private_home.chmod(0o555)
    yield private_home
    private_home.chmod(0o755)


skip_if_root = pytest.mark.skipif(os.geteuid() == 0, reason="root can write anywhere")


# ---- nothing in HOME ----

@skip_if_root
def test_install_and_fetch_with_a_read_only_home(source_repo, tmp_path, read_only_home,
                                                 drive_server):
    # The maintainer installs, another user fetches and checks status,
    # all with HOME read-only: nothing tries to write there
    prefix, inputs_root = tmp_path / "emu", tmp_path / "inputs"
    assert cli.main(["setup", "--yes", "--source", str(source_repo), "--prefix", str(prefix),
                     "--inputs-root", str(inputs_root), "--python", PYTHON,
                     "--batch", "none"]) == 0
    content = b"abc"
    drive_server.add_file("remote/emu_ref/a.data", content)
    release_dir = prefix / "ECCO-EIS" / "python" / "emu" / "releases" / "test-release"
    release_dir.mkdir()
    (release_dir / "release.json").write_text(json.dumps({
        "name": "test-release", "base_url": drive_server.base_url,
        "inventory_path": "emu/misc_build_inventory.emu_input_dir.txt",
        "path_map": {"emu_ref": "remote/emu_ref"}, "always_group": [],
        "tool_groups": {"samp": ["emu_ref"]}}))
    env = {"PATH": "/usr/bin:/bin", "HOME": str(read_only_home),
           "EMU_EARTHDATA_USER": drive_server.username,
           "EMU_WEBDAV_PASSWORD": drive_server.password}
    for args in (["inputs", "fetch", "--release", "test-release", "--all"],
                 ["inputs", "status", "--release", "test-release"],
                 ["inputs", "fetch", "--release", "test-release", "--all", "--verify-only"],
                 ["--version"]):
        result = subprocess.run([str(prefix / "bin" / "emu")] + args, capture_output=True,
                                text=True, env=env, cwd=str(tmp_path), stdin=subprocess.DEVNULL)
        assert result.returncode == 0, (args, result.stdout, result.stderr)
    assert list(read_only_home.iterdir()) == []
    assert (inputs_root / "test-release" / "emu_ref" / "a.data").read_bytes() == content


def test_guided_fetch_writes_home_files_only_when_agreed(remote, tmp_path, answers,
                                                         private_home, monkeypatch):
    # Typed credentials, offer declined: HOME stays empty
    monkeypatch.delenv("EMU_EARTHDATA_USER", raising=False)
    monkeypatch.delenv("EMU_WEBDAV_PASSWORD", raising=False)
    monkeypatch.setattr(cli, "_can_prompt", lambda: True)
    answers(str(tmp_path / "in"), "1", "", remote.username, remote.password, "n")
    assert cli.main(["inputs", "fetch"]) == 0
    assert list(private_home.iterdir()) == []


def test_screen_session_credentials_never_touch_home(remote, tmp_path, answers, private_home,
                                                     monkeypatch):
    # The session's temporary credentials file is outside HOME and gone afterwards
    from emu.inputs import session
    monkeypatch.setattr(session, "LONG_DOWNLOAD_SECONDS", 0)
    monkeypatch.setattr(session, "current_session", lambda: None)
    monkeypatch.setattr(session, "available_kind", lambda: "screen")
    monkeypatch.setattr(session, "free_name", lambda kind: "emu_fetch")
    seen = []

    def fake_start(kind, name, script):
        seen.append(script.split("\n", 1)[0])  # d=<cred dir>
        return True
    monkeypatch.setattr(session, "start", fake_start)
    answers(str(tmp_path / "in"), "1", "")
    assert cli.main(["inputs", "fetch"] + _creds(remote)) == 0
    cred_dir = seen[0].split("=", 1)[1].strip("'")
    assert not cred_dir.startswith(str(private_home))
    assert not os.path.exists(cred_dir)
    assert list(private_home.iterdir()) == []


# ---- a development checkout behaves as before ----

def test_checkout_without_install_fetches_as_before(remote, tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("EMU_HOME", raising=False)
    root = tmp_path / "in"
    assert cli.main(["inputs", "fetch", "--dir", str(root), "--all"] + _creds(remote)) == 0
    out = capsys.readouterr().out
    assert "3 downloaded, 0 already in place, 0 failed" in out and "All files in place." in out
    for path, content in FILES.items():
        assert (root / path).read_bytes() == content
    assert cli.main(["inputs", "status", "--dir", str(root)]) == 0
    assert "(100%) in place" in capsys.readouterr().out


def test_checkout_without_install_needs_dir_and_offers_no_batch(remote, tmp_path, answers,
                                                                monkeypatch, capsys):
    monkeypatch.delenv("EMU_HOME", raising=False)
    monkeypatch.setattr(cli, "_interactive", lambda: False)
    assert cli.main(["inputs", "fetch", "--all"]) == 2
    assert "--dir" in capsys.readouterr().err
    assert cli.main(["inputs", "fetch", "--dir", str(tmp_path / "x"), "--all",
                     "--mode", "batch"]) == 2


def test_checkout_version_is_the_package_version(monkeypatch, capsys):
    monkeypatch.delenv("EMU_HOME", raising=False)
    with pytest.raises(SystemExit):
        cli.main(["--version"])
    assert capsys.readouterr().out.strip() == "emu 0.1.0"


def test_existing_1_2a_directory_still_works_with_dir(remote, tmp_path, monkeypatch):
    # An install's default directory doesn't stop an explicit --dir (e.g.
    # singularity6's 1.2a emu_input_dir) from being used as before
    home = tmp_path / "emu"
    home.mkdir()
    (home / "site.json").write_text(json.dumps({"inputs_root": str(tmp_path / "emu_inputs")}))
    monkeypatch.setenv("EMU_HOME", str(home))
    old = tmp_path / "old_emu_input_dir"
    for path, content in FILES.items():
        (old / path).parent.mkdir(parents=True, exist_ok=True)
        (old / path).write_bytes(content)
    before = _tree(old)
    assert cli.main(["inputs", "fetch", "--dir", str(old), "--all"] + _creds(remote)) == 0
    after = _tree(old)
    assert {p: v for p, v in after.items() if p in before} == before  # inputs untouched
    assert remote.requests[1:] == []  # only the credential check: all files were good


# ---- fixes from the acceptance review (2026-12-05) ----

from emu.inputs import session as session_mod  # noqa: E402
from test_fetch_batch import pbs_site, cred_file  # noqa: E402,F401  (fixtures)


def test_batch_under_umask_077_leaves_directories_open(remote, pbs_site, cred_file, monkeypatch):
    # Review problem 1: the batch path made the input directory before
    # fetch() set umask 022
    monkeypatch.setattr(cli, "_interactive", lambda: False)
    old = os.umask(0o077)
    try:
        assert cli.main(["inputs", "fetch", "--all", "--mode", "batch", "--no-submit"]) == 0
    finally:
        os.umask(old)
    for path in (pbs_site.root.parent, pbs_site.root, pbs_site.root / "batch"):
        assert path.stat().st_mode & 0o005 == 0o005, path
    (script,) = (pbs_site.root / "batch").glob("*.pbs")
    assert script.stat().st_mode & 0o004


def test_session_under_umask_077_leaves_directory_open(remote, tmp_path, answers, monkeypatch):
    monkeypatch.setattr(session_mod, "LONG_DOWNLOAD_SECONDS", 0)
    monkeypatch.setattr(session_mod, "current_session", lambda: None)
    monkeypatch.setattr(session_mod, "available_kind", lambda: "screen")
    monkeypatch.setattr(session_mod, "free_name", lambda kind: "emu_fetch")
    monkeypatch.setattr(session_mod, "start", lambda kind, name, script: True)
    root = tmp_path / "in"
    answers(str(root), "1", "")
    old = os.umask(0o077)
    try:
        assert cli.main(["inputs", "fetch"] + _creds(remote)) == 0
    finally:
        os.umask(old)
    assert root.stat().st_mode & 0o005 == 0o005
    assert (root / "fetch_progress.log").stat().st_mode & 0o004


@pytest.mark.parametrize("break_it, expect", [
    ("settings", "settings.json"),       # malformed ~/.emu/settings.json
    ("emu_is_a_file", "~/.emu"),         # ~/.emu exists as a file
])
def test_bad_personal_settings_exit_2(remote, pbs_site, cred_file, private_home, monkeypatch,
                                      capsys, break_it, expect):
    monkeypatch.setattr(cli, "_interactive", lambda: False)
    if break_it == "settings":
        (private_home / ".emu").mkdir()
        (private_home / ".emu" / "settings.json").write_text("{oops")
    else:
        (private_home / ".emu").write_text("not a directory")
    code = cli.main(["inputs", "fetch", "--all", "--mode", "batch", "--no-submit",
                     "--pbs-directive", "-W group_list=g1", "--save-settings"])
    assert code == 2
    err = capsys.readouterr().err
    assert "Traceback" not in err and err.startswith("emu: ")


@skip_if_root
def test_unwritable_script_directory_exit_2(remote, pbs_site, cred_file, tmp_path, monkeypatch,
                                            capsys):
    monkeypatch.setattr(cli, "_interactive", lambda: False)
    ro = tmp_path / "ro"
    ro.mkdir(mode=0o555)
    try:
        assert cli.main(["inputs", "fetch", "--all", "--mode", "batch", "--no-submit",
                         "--script", str(ro / "job.pbs")]) == 2
        assert "Can't write" in capsys.readouterr().err
    finally:
        ro.chmod(0o755)


@skip_if_root
def test_unreadable_cred_file_exit_2(remote, private_home, tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("EMU_EARTHDATA_USER", raising=False)
    monkeypatch.delenv("EMU_WEBDAV_PASSWORD", raising=False)
    path = private_home / ".emu_cred"
    path.write_text("setenv EMU_EARTHDATA_USER u\n")
    path.chmod(0o000)
    try:
        assert cli.main(["inputs", "fetch", "--dir", str(tmp_path / "in"), "--all"]) == 2
        assert "Can't read" in capsys.readouterr().err
    finally:
        path.chmod(0o600)


def test_site_json_not_an_object_on_update_exit_2(source_repo, tmp_path, capsys):
    prefix = tmp_path / "emu"
    prefix.mkdir()
    (prefix / "site.json").write_text("[1]")
    assert cli.main(["setup", "--yes", "--source", str(source_repo), "--prefix", str(prefix),
                     "--python", PYTHON]) == 2
    assert "must be a JSON object" in capsys.readouterr().err


def test_end_of_input_at_a_fetch_prompt_exit_2(remote, monkeypatch, capsys):
    monkeypatch.setattr(cli, "_interactive", lambda: True)

    def eof(prompt=""):
        raise EOFError
    monkeypatch.setattr("builtins.input", eof)
    assert cli.main(["inputs", "fetch"] + _creds(remote)) == 2
    assert "Traceback" not in capsys.readouterr().err


def test_batch_job_keeps_the_other_fetch_options(remote, pbs_site, cred_file, monkeypatch,
                                                 tmp_path, capsys):
    # Review problem 5: --jobs/--tries/--no-postprocess were dropped
    monkeypatch.setattr(cli, "_interactive", lambda: False)
    path = tmp_path / "job.pbs"
    assert cli.main(["inputs", "fetch", "--all", "--mode", "batch", "--no-submit",
                     "--script", str(path), "--jobs", "4", "--tries", "9", "--no-postprocess",
                     "--time-limit", "2h"]) == 0
    text = path.read_text()
    assert "--jobs 4" in text and "--tries 9" in text and "--no-postprocess" in text
    assert "--time-limit 1410m" in text and "--time-limit 2h" not in text
    assert "--time-limit is set from the walltime" in capsys.readouterr().out


@pytest.mark.parametrize("option, value", [
    ("--pbs-directive", "-q long\nrm -rf ~"),
])
def test_directive_with_a_newline_is_refused(remote, pbs_site, cred_file, monkeypatch, capsys,
                                             option, value):
    monkeypatch.setattr(cli, "_interactive", lambda: False)
    assert cli.main(["inputs", "fetch", "--all", "--mode", "batch", "--no-submit",
                     option, value]) == 2
    assert "one line" in capsys.readouterr().err


def test_bad_front_end_name_is_refused(source_repo, tmp_path, capsys):
    assert cli.main(["setup", "--yes", "--source", str(source_repo), "--prefix",
                     str(tmp_path / "emu"), "--inputs-root", str(tmp_path / "in"),
                     "--python", PYTHON, "--batch", "pbs", "--front-end", "pfe/x"]) == 2
    assert "batch.front_end" in capsys.readouterr().err


def test_session_runs_the_install_emu(remote, tmp_path, answers, monkeypatch):
    # Review problem 11: the session should run <EMU_HOME>/bin/emu
    home = tmp_path / "emu"
    (home / "bin").mkdir(parents=True)
    (home / "site.json").write_text(json.dumps({"inputs_root": str(tmp_path / "inputs")}))
    monkeypatch.setenv("EMU_HOME", str(home))
    monkeypatch.setattr(session_mod, "LONG_DOWNLOAD_SECONDS", 0)
    monkeypatch.setattr(session_mod, "current_session", lambda: None)
    monkeypatch.setattr(session_mod, "available_kind", lambda: "screen")
    monkeypatch.setattr(session_mod, "free_name", lambda kind: "emu_fetch")
    scripts = []
    monkeypatch.setattr(session_mod, "start", lambda k, n, script: scripts.append(script) or True)
    answers("", "1", "")
    assert cli.main(["inputs", "fetch"] + _creds(remote)) == 0
    assert f"{home}/bin/emu inputs fetch" in scripts[0]


def test_update_with_a_live_fetch(source_repo, tmp_path, capsys):
    # Review problem 3: a running fetch's lock under the inputs root
    import socket
    prefix, inputs_root = tmp_path / "emu", tmp_path / "inputs"
    assert cli.main(["setup", "--yes", "--source", str(source_repo), "--prefix", str(prefix),
                     "--inputs-root", str(inputs_root), "--python", PYTHON,
                     "--batch", "none"]) == 0
    lock = inputs_root / "v4r4-llc90-flux" / ".emu_fetch.lock"
    lock.write_text(json.dumps({"pid": os.getpid(), "host": socket.gethostname()}))
    capsys.readouterr()
    assert cli.main(["setup", "--yes", "--source", str(source_repo),
                     "--prefix", str(prefix)]) == 2
    assert "a fetch may be running" in capsys.readouterr().err
    # A stale lock (no such process) doesn't count
    lock.write_text(json.dumps({"pid": 2**22 + 12345, "host": socket.gethostname()}))
    assert cli.main(["setup", "--yes", "--source", str(source_repo),
                     "--prefix", str(prefix)]) == 0


def test_guided_setup_checks_space_for_the_install(source_repo, tmp_path, monkeypatch, capsys):
    # Review problem 7: the install directory gets a space check too
    from emu.setup import checks, guided
    small, good = tmp_path / "small", tmp_path / "emu"

    def space(path, needed_bytes, needed_files, **kw):
        if str(path).startswith(str(small)):
            return checks.CheckResult(checks.PROBLEM, "Not enough space (test)")
        return checks.CheckResult(checks.OK, "Enough space (test)")
    monkeypatch.setattr(checks, "check_space", space)
    monkeypatch.setattr(guided, "detect_batch", lambda: "none")
    monkeypatch.setattr(cli, "_interactive", lambda: True)
    queue = [str(small), str(good), str(tmp_path / "inputs"), "", "", "", ""]  # batch, images, go
    monkeypatch.setattr("builtins.input", lambda prompt="": queue.pop(0))
    assert cli.main(["setup", "--source", str(source_repo), "--python", PYTHON]) == 0
    assert "Not enough space (test) Choose another directory." in capsys.readouterr().out
    assert (good / "bin" / "emu").exists()


def test_someone_elses_directory_names_who_can_fetch(remote, tmp_path, monkeypatch, capsys):
    # Review problem 6: a shared input directory owned by the maintainer
    from emu.setup import checks
    monkeypatch.setattr(checks, "check_writable", lambda root: checks.CheckResult(
        checks.PROBLEM, f"Can't write to {root} (owned by maint): Permission denied."))
    monkeypatch.setattr(checks, "owner_name", lambda path: "maint")
    assert cli.main(["inputs", "fetch", "--dir", str(tmp_path / "in"), "--all"]
                    + _creds(remote)) == 2
    assert "Ask maint to fetch the missing inputs" in capsys.readouterr().err
