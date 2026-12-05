"""Tests for fetch and status on an install (plan Task 8): the default
input directory from the site settings, the space and write checks
before downloading (asked again in guided mode), and files readable by
other users whatever the user's umask.
"""

import json
import os
import stat

import pytest

from emu import cli
from emu.setup import checks
from test_cli_fetch import FILES, _creds, remote  # noqa: F401  (fixture)
from test_cli_guided import answers  # noqa: F401  (fixture)


@pytest.fixture
def site(tmp_path, monkeypatch):
    """An install's site settings (EMU_HOME), with its inputs root."""
    home = tmp_path / "emu"
    home.mkdir()
    inputs_root = tmp_path / "emu_inputs"
    (home / "site.json").write_text(json.dumps({"inputs_root": str(inputs_root)}))
    monkeypatch.setenv("EMU_HOME", str(home))
    return inputs_root


def _space(result_for):
    """A stand-in for checks.check_space: result_for(path) -> (level, message)."""
    def check(path, needed_bytes, needed_files, **kw):
        level, message = result_for(str(path))
        return checks.CheckResult(level, message)
    return check


# ---- default directory ----

def test_fetch_defaults_to_the_release_directory(remote, site, monkeypatch):
    monkeypatch.setattr(cli, "_interactive", lambda: False)
    assert cli.main(["inputs", "fetch", "--all"] + _creds(remote)) == 0
    assert (site / "test-release" / "emu_ref" / "XC.data").exists()


def test_explicit_dir_still_wins(remote, site, tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "_interactive", lambda: False)
    other = tmp_path / "old_1.2a_dir"
    assert cli.main(["inputs", "fetch", "--dir", str(other), "--all"] + _creds(remote)) == 0
    assert (other / "emu_ref" / "XC.data").exists() and not site.exists()


def test_guided_default_is_the_release_directory(remote, site, answers):
    state = answers("", "1", "")
    assert cli.main(["inputs", "fetch"] + _creds(remote)) == 0
    assert f"[default: {site / 'test-release'}]" in state["prompts"][0]
    assert (site / "test-release" / "emu_ref" / "XC.data").exists()


def test_status_defaults_to_the_release_directory(remote, site, monkeypatch, capsys):
    monkeypatch.setattr(cli, "_interactive", lambda: False)
    assert cli.main(["inputs", "fetch", "--all"] + _creds(remote)) == 0
    capsys.readouterr()
    assert cli.main(["inputs", "status", "--release", "test-release"]) == 0
    out = capsys.readouterr().out
    assert str(site / "test-release") in out and "(100%) in place" in out


def test_without_an_install_status_still_needs_dir(monkeypatch, capsys):
    monkeypatch.delenv("EMU_HOME", raising=False)
    assert cli.main(["inputs", "status"]) == 2
    assert "--dir" in capsys.readouterr().err


def test_without_an_install_fetch_still_needs_dir(monkeypatch, capsys):
    monkeypatch.delenv("EMU_HOME", raising=False)
    monkeypatch.setattr(cli, "_interactive", lambda: False)
    assert cli.main(["inputs", "fetch", "--all"]) == 2
    assert "--dir" in capsys.readouterr().err


def test_bad_site_settings_exit_2(tmp_path, monkeypatch, capsys):
    (tmp_path / "site.json").write_text("{oops")
    monkeypatch.setenv("EMU_HOME", str(tmp_path))
    assert cli.main(["inputs", "status"]) == 2
    assert "site.json" in capsys.readouterr().err


# ---- space and write checks ----

def test_not_enough_space_stops_before_downloading(remote, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(checks, "check_space",
                        _space(lambda p: (checks.PROBLEM, "Not enough space (test numbers)")))
    root = tmp_path / "in"
    assert cli.main(["inputs", "fetch", "--dir", str(root), "--all"] + _creds(remote)) == 2
    assert "Not enough space (test numbers)" in capsys.readouterr().err
    assert remote.requests == []


def test_no_space_check_skips_it(remote, tmp_path, monkeypatch):
    monkeypatch.setattr(checks, "check_space",
                        _space(lambda p: (checks.PROBLEM, "Not enough space (test)")))
    root = tmp_path / "in"
    assert cli.main(["inputs", "fetch", "--dir", str(root), "--all", "--no-space-check"]
                    + _creds(remote)) == 0


def test_space_warning_goes_ahead(remote, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(checks, "check_space",
                        _space(lambda p: (checks.WARNING, "Little room to spare (test)")))
    assert cli.main(["inputs", "fetch", "--dir", str(tmp_path / "in"), "--all"]
                    + _creds(remote)) == 0
    assert "Little room to spare (test)" in capsys.readouterr().out


def test_space_needed_counts_only_what_is_missing(remote, tmp_path, monkeypatch):
    root = tmp_path / "in"
    assert cli.main(["inputs", "fetch", "--dir", str(root), "--all"] + _creds(remote)) == 0
    asked = []

    def check(path, needed_bytes, needed_files, **kw):
        asked.append((needed_bytes, needed_files))
        return checks.CheckResult(checks.OK, "ok")
    monkeypatch.setattr(checks, "check_space", check)
    assert cli.main(["inputs", "fetch", "--dir", str(root), "--all"] + _creds(remote)) == 0
    assert asked == [(0, 0)]


@pytest.mark.skipif(os.geteuid() == 0, reason="root can write anywhere")
def test_unwritable_directory_stops_naming_the_owner(remote, tmp_path, capsys):
    ro = tmp_path / "ro"
    ro.mkdir(mode=0o555)
    try:
        assert cli.main(["inputs", "fetch", "--dir", str(ro), "--all"] + _creds(remote)) == 2
        err = capsys.readouterr().err
        assert "Can't write to" in err and "owned by" in err
        assert remote.requests == []
    finally:
        ro.chmod(0o755)


def test_verify_needs_no_space_check(tmp_path, remote, monkeypatch):
    root = tmp_path / "in"
    assert cli.main(["inputs", "fetch", "--dir", str(root), "--all"] + _creds(remote)) == 0
    monkeypatch.setattr(checks, "check_space",
                        _space(lambda p: (checks.PROBLEM, "Not enough space (test)")))
    assert cli.main(["inputs", "fetch", "--dir", str(root), "--all", "--verify-only"]) == 0


@pytest.mark.skipif(os.geteuid() == 0, reason="root can write anywhere")
def test_verify_needs_the_write_check(tmp_path, remote, capsys):
    root = tmp_path / "in"
    assert cli.main(["inputs", "fetch", "--dir", str(root), "--all"] + _creds(remote)) == 0
    root.chmod(0o555)
    try:
        assert cli.main(["inputs", "fetch", "--dir", str(root), "--all", "--verify-only"]) == 2
        assert "Can't write to" in capsys.readouterr().err
    finally:
        root.chmod(0o755)


@pytest.mark.skipif(os.geteuid() == 0, reason="root can write anywhere")
def test_guided_asks_again_after_a_failed_check(remote, tmp_path, answers, monkeypatch,
                                                capsys):
    ro = tmp_path / "ro"
    ro.mkdir(mode=0o555)
    small, good = tmp_path / "small", tmp_path / "good"
    monkeypatch.setattr(checks, "check_space", _space(
        lambda p: (checks.PROBLEM, "Not enough space (test)") if p.startswith(str(small))
        else (checks.OK, "Enough space (test)")))
    try:
        # dir (unwritable), samp; asked again: low space -> 1) another; good; go
        answers(str(ro), "1", str(small), "1", str(good), "")
        assert cli.main(["inputs", "fetch"] + _creds(remote)) == 0
    finally:
        ro.chmod(0o755)
    out = capsys.readouterr().out
    assert "Can't write to" in out and "Not enough space (test)" in out
    assert (good / "emu_ref" / "XC.data").exists()
    assert not small.exists()


def test_guided_low_space_can_be_kept(remote, tmp_path, answers, monkeypatch):
    monkeypatch.setattr(checks, "check_space",
                        _space(lambda p: (checks.PROBLEM, "Not enough space (test)")))
    root = tmp_path / "in"
    answers(str(root), "1", "2", "")  # dir, samp, keep this one, start
    assert cli.main(["inputs", "fetch"] + _creds(remote)) == 0
    assert (root / "emu_ref" / "XC.data").exists()


# ---- readable by other users ----

def test_files_are_readable_by_others_under_umask_077(remote, tmp_path):
    root = tmp_path / "in"
    old = os.umask(0o077)
    try:
        assert cli.main(["inputs", "fetch", "--dir", str(root), "--all", "--tries", "1"]
                        + _creds(remote)) == 0
        assert cli.main(["inputs", "fetch", "--dir", str(root), "--all", "--verify-only"]) == 0
    finally:
        os.umask(old)
    for path in [root, *root.rglob("*")]:
        mode = path.stat().st_mode
        assert mode & stat.S_IROTH, f"{path} not readable by others ({oct(mode)})"
        if path.is_dir():
            assert mode & stat.S_IXOTH, f"{path} not enterable by others"
    assert os.umask(old) == old  # the caller's umask is back afterwards


def test_failure_report_is_readable_by_others(remote, tmp_path):
    remote.set_fault("remote/emu_ref/YC.data", status=404)
    root = tmp_path / "in"
    old = os.umask(0o077)
    try:
        assert cli.main(["inputs", "fetch", "--dir", str(root), "--all", "--tries", "1"]
                        + _creds(remote)) == 1
    finally:
        os.umask(old)
    assert (root / "fetch_failures.txt").stat().st_mode & stat.S_IROTH
