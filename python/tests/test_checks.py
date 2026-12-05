"""Tests for the space, quota and access checks (emu.setup.checks)."""

import os
import stat

import pytest

from emu.setup import checks
from emu.setup.checks import OK, PROBLEM, WARNING

GB = 10**9


class FakeStatvfs:
    """A stand-in for os.statvfs results."""

    def __init__(self, free_bytes, free_files=10**9, total_files=10**9, frsize=4096):
        self.f_frsize = frsize
        self.f_bavail = free_bytes // frsize
        self.f_favail = free_files
        self.f_files = total_files


def _statvfs(free_bytes, **kw):
    seen = []

    def fake(path):
        seen.append(path)
        return FakeStatvfs(free_bytes, **kw)
    fake.seen = seen
    return fake


def _no_quota(path):
    return None, "quota not checked (test)"


skip_if_root = pytest.mark.skipif(os.geteuid() == 0, reason="root can write anywhere")


# ---- check_writable ----

def test_writable_directory(tmp_path):
    result = checks.check_writable(str(tmp_path))
    assert result.level == OK
    assert os.listdir(tmp_path) == []  # the test file is gone


def test_missing_directory_is_checked_at_its_parent(tmp_path):
    target = tmp_path / "a" / "b"
    result = checks.check_writable(str(target))
    assert result.level == OK and "will be created" in result.message
    assert not (tmp_path / "a").exists()  # nothing created
    assert os.listdir(tmp_path) == []


@skip_if_root
def test_read_only_directory_names_the_owner(tmp_path):
    ro = tmp_path / "ro"
    ro.mkdir()
    ro.chmod(0o555)
    try:
        result = checks.check_writable(str(ro))
        assert result.level == PROBLEM
        assert f"Can't write to {ro}" in result.message
        assert f"owned by {checks.owner_name(str(ro))}" in result.message
        assert os.listdir(ro) == []
    finally:
        ro.chmod(0o755)


@skip_if_root
def test_missing_directory_under_a_read_only_one(tmp_path):
    ro = tmp_path / "ro"
    ro.mkdir()
    ro.chmod(0o555)
    try:
        result = checks.check_writable(str(ro / "new"))
        assert result.level == PROBLEM and f"Can't write to {ro}" in result.message
    finally:
        ro.chmod(0o755)


def test_path_that_is_a_file(tmp_path):
    f = tmp_path / "file"
    f.write_text("x")
    result = checks.check_writable(str(f))
    assert result.level == PROBLEM and "not a directory" in result.message


# ---- check_space ----

def test_enough_space(tmp_path):
    result = checks.check_space(str(tmp_path), 100 * GB, 1000,
                                statvfs=_statvfs(1000 * GB), quota=_no_quota)
    assert result.level == OK
    assert "100.0 GB needed" in result.message and "1,000.0 GB free" in result.message
    assert "quota not checked (test)" in result.message


def test_little_headroom_is_a_warning(tmp_path):
    result = checks.check_space(str(tmp_path), 100 * GB, 1000,
                                statvfs=_statvfs(105 * GB), quota=_no_quota)
    assert result.level == WARNING and "little room to spare" in result.message


def test_not_enough_space(tmp_path):
    result = checks.check_space(str(tmp_path), 100 * GB, 1000,
                                statvfs=_statvfs(40 * GB), quota=_no_quota)
    assert result.level == PROBLEM
    assert "Not enough space" in result.message and "40.0 GB free" in result.message


def test_not_enough_files(tmp_path):
    result = checks.check_space(str(tmp_path), 1 * GB, 157_615,
                                statvfs=_statvfs(1000 * GB, free_files=50_000), quota=_no_quota)
    assert result.level == PROBLEM and "157,615 files needed, 50,000 can be created" in result.message


def test_filesystem_without_a_file_count_skips_that_check(tmp_path):
    result = checks.check_space(str(tmp_path), 1 * GB, 157_615,
                                statvfs=_statvfs(1000 * GB, free_files=0, total_files=0),
                                quota=_no_quota)
    assert result.level == OK


def test_measured_at_the_nearest_existing_parent(tmp_path):
    fake = _statvfs(1000 * GB)
    checks.check_space(str(tmp_path / "not" / "yet"), GB, 1, statvfs=fake, quota=_no_quota)
    assert fake.seen == [str(tmp_path)]


def test_quota_limits_the_space(tmp_path):
    def quota(path):
        return checks.Quota(used_bytes=900 * GB, limit_bytes=950 * GB,
                            used_files=10, limit_files=None), "Lustre quota for me"
    result = checks.check_space(str(tmp_path), 100 * GB, 1000,
                                statvfs=_statvfs(10_000 * GB), quota=quota)
    assert result.level == PROBLEM
    assert "50.0 GB left in your quota" in result.message


def test_quota_limits_the_files(tmp_path):
    def quota(path):
        return checks.Quota(used_bytes=0, limit_bytes=None,
                            used_files=400_000, limit_files=500_000), "Lustre quota for me"
    result = checks.check_space(str(tmp_path), 1 * GB, 157_615,
                                statvfs=_statvfs(10_000 * GB), quota=quota)
    assert result.level == PROBLEM and "100,000 files left in your quota" in result.message


def test_nothing_needed_is_ok(tmp_path):
    result = checks.check_space(str(tmp_path), 0, 0, statvfs=_statvfs(0), quota=_no_quota)
    assert result.level == OK


# ---- Lustre quota ----

MOUNTS = """\
rootfs / rootfs rw 0 0
/dev/sda1 / xfs rw 0 0
10.0.0.1@o2ib:/nbp1 /nobackupp1 lustre rw 0 0
server:/home /home nfs4 rw 0 0
-hosts /net/srv/dir\\040with\\040space autofs rw 0 0
srv:/x /net/srv/dir\\040with\\040space nfs4 rw 0 0
"""


def test_mount_of_picks_the_longest_and_latest():
    assert checks.mount_of("/nobackupp1/me/emu", MOUNTS) == ("/nobackupp1", "lustre")
    assert checks.mount_of("/home/me", MOUNTS) == ("/home", "nfs4")
    assert checks.mount_of("/tmp/x", MOUNTS) == ("/", "xfs")
    assert checks.mount_of("/net/srv/dir with space/a", MOUNTS) == ("/net/srv/dir with space",
                                                                    "nfs4")


def _lfs(stdout, returncode=0):
    calls = []

    class Done:
        pass

    def run(argv, **kw):
        calls.append(argv)
        d = Done()
        d.returncode, d.stdout, d.stderr = returncode, stdout, ""
        return d
    run.calls = calls
    return run


def test_lustre_quota_parsed():
    # kbytes used, soft quota, hard limit, grace, files used, soft, hard, grace
    out = "    /nobackupp1  1000000  2000000  3000000  -  1200  250000  300000  -\n"
    run = _lfs(out)
    quota, note = checks.lustre_quota("/nobackupp1/me", user="me", mounts=MOUNTS,
                                      which=lambda n: "/usr/bin/lfs", run=run)
    assert run.calls == [["lfs", "quota", "-q", "-u", "me", "/nobackupp1"]]
    # The soft quota is the limit that matters (past it, a grace period starts)
    assert (quota.used_bytes, quota.limit_bytes) == (1000000 * 1024, 2000000 * 1024)
    assert (quota.used_files, quota.limit_files) == (1200, 250000)
    assert "Lustre quota" in note


def test_lustre_quota_name_on_its_own_line_and_over_quota_star():
    out = "/a/very/long/lustre/name\n   2000001*  2000000  3000000  6d  10  0  0  -\n"
    quota, _ = checks.lustre_quota("/nobackupp1/me", user="me", mounts=MOUNTS,
                                   which=lambda n: "/usr/bin/lfs", run=_lfs(out))
    assert quota.used_bytes == 2000001 * 1024 and quota.limit_bytes == 2000000 * 1024
    assert quota.limit_files is None  # 0 means no limit


def test_lustre_quota_hard_limit_when_no_soft():
    out = "/nobackupp1 10 0 3000000 - 1 0 9 -\n"
    quota, _ = checks.lustre_quota("/nobackupp1/me", user="me", mounts=MOUNTS,
                                   which=lambda n: "/usr/bin/lfs", run=_lfs(out))
    assert quota.limit_bytes == 3000000 * 1024 and quota.limit_files == 9


def test_lustre_quota_no_limits():
    out = "/nobackupp1 10 0 0 - 1 0 0 -\n"
    quota, _ = checks.lustre_quota("/nobackupp1/me", user="me", mounts=MOUNTS,
                                   which=lambda n: "/usr/bin/lfs", run=_lfs(out))
    assert quota.limit_bytes is None and quota.limit_files is None


def test_lustre_without_lfs():
    quota, note = checks.lustre_quota("/nobackupp1/me", user="me", mounts=MOUNTS,
                                      which=lambda n: None, run=_lfs(""))
    assert quota is None and "lfs" in note and "not found" in note


def test_lfs_failure_or_odd_output():
    for run in (_lfs("", returncode=1), _lfs("something unexpected\n")):
        quota, note = checks.lustre_quota("/nobackupp1/me", user="me", mounts=MOUNTS,
                                          which=lambda n: "/usr/bin/lfs", run=run)
        assert quota is None and "could not be read" in note


def test_non_lustre_quota_not_checked():
    run = _lfs("")
    quota, note = checks.lustre_quota("/home/me", user="me", mounts=MOUNTS,
                                      which=lambda n: "/usr/bin/lfs", run=run)
    assert quota is None and note == "quota not checked (nfs4 filesystem)"
    assert run.calls == []


# ---- unreadable_parents ----

def test_unreadable_parents(tmp_path):
    closed = tmp_path / "closed"
    inner = closed / "open" / "emu"
    inner.mkdir(parents=True)
    tmp_path.chmod(tmp_path.stat().st_mode | stat.S_IXOTH)
    (closed / "open").chmod(0o755)
    closed.chmod(0o750)
    try:
        found = checks.unreadable_parents(str(inner))
        dirs = [d for d, _ in found]
        assert str(closed) in dirs and str(closed / "open") not in dirs
        assert (str(closed), f"chmod o+x {closed}") in found
        assert str(inner) not in dirs  # the directory itself isn't a parent
    finally:
        closed.chmod(0o755)


def test_unreadable_parents_of_a_missing_path(tmp_path):
    closed = tmp_path / "closed"
    closed.mkdir()
    closed.chmod(0o700)
    try:
        dirs = [d for d, _ in checks.unreadable_parents(str(closed / "not" / "yet"))]
        assert str(closed) in dirs
    finally:
        closed.chmod(0o755)


# ---- helpers ----

def test_nearest_existing(tmp_path):
    assert checks.nearest_existing(str(tmp_path / "a" / "b")) == str(tmp_path)
    assert checks.nearest_existing(str(tmp_path)) == str(tmp_path)
