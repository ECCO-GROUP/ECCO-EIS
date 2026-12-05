"""Tests for the EMU version and the install record (emu.setup.record)."""

import os
import subprocess

import pytest

from emu import __version__, cli
from emu.setup import record
from emu.setup.record import VersionError


def _git(repo, *args):
    subprocess.run(["git", "-C", str(repo)] + list(args), check=True, capture_output=True,
                   env=dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@x",
                            GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@x"))


@pytest.fixture
def repo(tmp_path):
    """A small git repo with one tracked file and one commit."""
    r = tmp_path / "src"
    r.mkdir()
    _git(r, "init", "-q")
    (r / "a.txt").write_text("one\n")
    _git(r, "add", "a.txt")
    _git(r, "commit", "-q", "-m", "first")
    return r


def _head(repo):
    return subprocess.run(["git", "-C", str(repo), "rev-parse", "--short=7", "HEAD"],
                          capture_output=True, text=True, check=True).stdout.strip()


# ---- source_version ----

def test_untagged_repo_gives_the_commit(repo):
    v = record.source_version(str(repo))
    assert v.version == _head(repo) and not v.dirty


def test_tagged_repo(repo):
    _git(repo, "tag", "v9.9")
    assert record.source_version(str(repo)).version == "v9.9"
    (repo / "b.txt").write_text("two\n")
    _git(repo, "add", "b.txt")
    _git(repo, "commit", "-q", "-m", "second")
    assert record.source_version(str(repo)).version == f"v9.9-1-g{_head(repo)}"


def test_changed_tracked_file_is_dirty(repo):
    (repo / "a.txt").write_text("changed\n")
    v = record.source_version(str(repo))
    assert v.dirty and v.version.endswith("-dirty")
    assert v.changed == ["a.txt"]


def test_staged_change_is_dirty(repo):
    (repo / "a.txt").write_text("changed\n")
    _git(repo, "add", "a.txt")
    assert record.source_version(str(repo)).dirty


def test_untracked_file_is_not_dirty(repo):
    (repo / "new.txt").write_text("x\n")
    v = record.source_version(str(repo))
    assert not v.dirty and v.changed == []


def test_not_a_git_repo(tmp_path):
    with pytest.raises(VersionError, match="not a git checkout"):
        record.source_version(str(tmp_path))


def test_installed_version_file(tmp_path):
    (tmp_path / "VERSION").write_text("v1.2a-ref-29-g7ec5142\n")
    assert record.installed_version(str(tmp_path)) == "v1.2a-ref-29-g7ec5142"
    assert record.installed_version(str(tmp_path / "none")) is None


# ---- append_record ----

FIELDS = dict(action="install", user="me", host="pfe22", version="v1.2a-ref-29-g7ec5142",
              releases=["v4r4-llc90-flux"], prefix="/nobackup/me/emu",
              python="3.9.12 (/usr/bin/python3)", source="/nobackup/me/ECCO-EIS")


def test_record_line_has_every_field(tmp_path):
    path = tmp_path / "install_record.txt"
    record.append_record(str(path), when="2026-12-05T10:15:02-0800", **FIELDS)
    line = path.read_text()
    assert line.endswith("\n") and line.count("\n") == 1
    assert line.rstrip("\n").split("\t") == [
        "2026-12-05T10:15:02-0800", "install", "user=me", "host=pfe22",
        "version=v1.2a-ref-29-g7ec5142", "release=v4r4-llc90-flux", "prefix=/nobackup/me/emu",
        "python=3.9.12 (/usr/bin/python3)", "source=/nobackup/me/ECCO-EIS"]


def test_records_are_appended_never_rewritten(tmp_path):
    path = tmp_path / "install_record.txt"
    record.append_record(str(path), when="2026-12-05T10:00:00-0800", **FIELDS)
    first = path.read_text()
    record.append_record(str(path), when="2026-12-06T09:00:00-0800",
                         **dict(FIELDS, action="update", releases=["a", "b"]))
    text = path.read_text()
    assert text.startswith(first)
    second = text[len(first):].rstrip("\n").split("\t")
    assert second[1] == "update" and "release=a,b" in second


def test_record_file_is_readable_by_all(tmp_path):
    path = tmp_path / "install_record.txt"
    old = os.umask(0o077)
    try:
        record.append_record(str(path), **FIELDS)
    finally:
        os.umask(old)
    assert path.stat().st_mode & 0o777 == 0o644


def test_default_time_is_now_with_zone(tmp_path):
    path = tmp_path / "install_record.txt"
    record.append_record(str(path), **FIELDS)
    stamp = path.read_text().split("\t")[0]
    assert len(stamp) == len("2026-12-05T10:15:02-0800") and stamp[10] == "T"


def test_tabs_and_newlines_in_values_cannot_break_a_line(tmp_path):
    path = tmp_path / "install_record.txt"
    record.append_record(str(path), **dict(FIELDS, prefix="/a\tb\nc"))
    assert path.read_text().count("\n") == 1
    assert "prefix=/a b c" in path.read_text()


# ---- emu --version ----

def test_version_in_a_development_checkout(monkeypatch, capsys):
    monkeypatch.delenv("EMU_HOME", raising=False)
    with pytest.raises(SystemExit):
        cli.main(["--version"])
    assert capsys.readouterr().out.strip() == f"emu {__version__}"


def test_version_of_an_install(tmp_path, monkeypatch, capsys):
    (tmp_path / "ECCO-EIS").mkdir()
    (tmp_path / "ECCO-EIS" / "VERSION").write_text("v1.2a-ref-29-g7ec5142\n")
    monkeypatch.setenv("EMU_HOME", str(tmp_path))
    with pytest.raises(SystemExit):
        cli.main(["--version"])
    assert capsys.readouterr().out == (
        f"emu {__version__} (EMU v1.2a-ref-29-g7ec5142, installed in {tmp_path})\n")
