"""Checks run before writing to a location: write access, free space and
quota, and whether other users can reach it.

Each check returns a CheckResult with a level (OK, WARNING or PROBLEM)
and a message giving the numbers, so the caller can show it and ask for
another location. Nothing here changes permissions or creates
directories; the write check leaves no file behind.
"""

import os
import pwd
import shutil
import subprocess

OK = "ok"
WARNING = "warning"
PROBLEM = "problem"

# Less than this much room beyond what's needed is worth a warning
HEADROOM = 0.10

GB = 10**9


class CheckResult:
    """The outcome of one check."""

    def __init__(self, level, message):
        self.level = level
        self.message = message

    def __repr__(self):
        return f"CheckResult({self.level!r}, {self.message!r})"


class Quota:
    """A user's usage and limits on one filesystem (None = no limit)."""

    def __init__(self, used_bytes, limit_bytes, used_files, limit_files):
        self.used_bytes = used_bytes
        self.limit_bytes = limit_bytes
        self.used_files = used_files
        self.limit_files = limit_files


def nearest_existing(path):
    """path itself if it exists, else its nearest existing parent."""
    path = os.path.abspath(path)
    while not os.path.exists(path):
        parent = os.path.dirname(path)
        if parent == path:
            break
        path = parent
    return path


def owner_name(path):
    """The user name owning path (or its uid if it has no name)."""
    uid = os.stat(path).st_uid
    try:
        return pwd.getpwuid(uid).pw_name
    except KeyError:
        return str(uid)


def check_writable(path):
    """Whether this user can create files in directory `path` (or, if
    it doesn't exist yet, in its nearest existing parent). Actually
    creates, writes, syncs and deletes a test file, which is more
    reliable than os.access on NFS and with access-control lists.
    """
    path = os.path.abspath(path)
    target = nearest_existing(path)

    # An existing non-directory can't hold the files
    if not os.path.isdir(target):
        return CheckResult(PROBLEM, f"{target} exists and is not a directory.")

    # Try to create, write and remove a test file there
    test_file = os.path.join(target, f".emu_write_test.{os.getpid()}")
    try:
        fd = os.open(test_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            os.write(fd, b"emu write test\n")
            os.fsync(fd)
        finally:
            os.close(fd)
            os.unlink(test_file)
    except OSError as error:
        return CheckResult(PROBLEM, f"Can't write to {target} (owned by {owner_name(target)}): "
                                    f"{error.strerror}.")

    # Writable: say whether the directory still has to be created
    if target != path:
        return CheckResult(OK, f"{path} will be created (in {target}, writable).")
    return CheckResult(OK, f"{path} is writable.")


def mount_of(path, mounts_text):
    """(mount point, filesystem type) of the mount holding path, from
    /proc/mounts text. The longest matching mount point wins, and among
    equal ones the last listed (the one mounted on top).
    """
    path = os.path.abspath(path)
    best = ("/", "unknown")
    for line in mounts_text.splitlines():
        fields = line.split()
        if len(fields) < 3:
            continue
        # /proc/mounts writes spaces etc. in paths as octal escapes
        point = fields[1].encode().decode("unicode_escape")
        if path == point or path.startswith(point.rstrip("/") + "/"):
            if len(point) >= len(best[0]):
                best = (point, fields[2])
    return best


def _read_mounts():
    try:
        with open("/proc/mounts") as f:
            return f.read()
    except OSError:
        return ""


def lustre_quota(path, user=None, mounts=None, which=shutil.which, run=subprocess.run):
    """The user's Lustre quota for the filesystem holding path, as
    (Quota or None, note). The note says what was checked, or why the
    quota could not be (other filesystem type, no `lfs`, odd output).
    """
    user = user or pwd.getpwuid(os.getuid()).pw_name
    mounts = _read_mounts() if mounts is None else mounts
    point, fstype = mount_of(os.path.realpath(path), mounts)

    # Only Lustre quotas are read here
    if fstype != "lustre":
        return None, f"quota not checked ({fstype} filesystem)"
    if which("lfs") is None:
        return None, "quota not checked (Lustre, but the lfs command was not found)"

    # `lfs quota -q -u USER MOUNT`: one line per filesystem, possibly with
    # the name on a line of its own; the numbers are kbytes used, soft
    # quota, hard limit, grace, files used, soft quota, hard limit, grace
    try:
        result = run(["lfs", "quota", "-q", "-u", user, point], capture_output=True, text=True,
                     timeout=60)
    except (OSError, subprocess.SubprocessError):
        result = None
    numbers = []
    if result is not None and result.returncode == 0:
        tokens = result.stdout.split()
        numbers = tokens[1:]  # skip the filesystem name
    try:
        used_kb, soft_kb, hard_kb = (int(numbers[i].rstrip("*")) for i in (0, 1, 2))
        used_files, soft_files, hard_files = (int(numbers[i].rstrip("*")) for i in (4, 5, 6))
    except (IndexError, ValueError):
        return None, f"quota not checked (Lustre quota for {point} could not be read)"

    # The soft quota is the one that matters (past it a grace period
    # starts); 0 means no limit
    def limit(soft, hard):
        value = soft or hard
        return value or None
    limit_kb = limit(soft_kb, hard_kb)
    quota = Quota(used_bytes=used_kb * 1024,
                  limit_bytes=limit_kb * 1024 if limit_kb else None,
                  used_files=used_files, limit_files=limit(soft_files, hard_files))
    return quota, f"Lustre quota for {user} on {point}"


def check_space(path, needed_bytes, needed_files, statvfs=os.statvfs, quota=lustre_quota):
    """Whether there is room at path for needed_bytes in needed_files new
    files: free space and free file slots of the filesystem, and the
    user's quota where it can be read. PROBLEM if anything is short,
    WARNING if less than 10% would be left to spare.
    """
    target = nearest_existing(path)

    # What the filesystem has free (a total of 0 files means it has no
    # fixed number of files, as on some network filesystems)
    st = statvfs(target)
    free_bytes = st.f_bavail * st.f_frsize
    free_files = st.f_favail if st.f_files else None
    parts = [f"{needed_bytes / GB:,.1f} GB needed, {free_bytes / GB:,.1f} GB free"]
    available = [(free_bytes, "free")]
    available_files = [(free_files, "can be created")] if free_files is not None else []

    # What the user's quota leaves
    q, note = quota(path)
    if q is not None:
        if q.limit_bytes is not None:
            left = max(q.limit_bytes - q.used_bytes, 0)
            parts.append(f"{left / GB:,.1f} GB left in your quota")
            available.append((left, "left in your quota"))
        if q.limit_files is not None:
            available_files.append((max(q.limit_files - q.used_files, 0),
                                    "files left in your quota"))

    # Compare what's needed with the tightest limit
    bytes_left, bytes_where = min(available, key=lambda a: a[0])
    detail = f"{'; '.join(parts)} ({note})"
    if needed_bytes > bytes_left:
        return CheckResult(PROBLEM, f"Not enough space in {target}: {needed_bytes / GB:,.1f} GB "
                                    f"needed, {bytes_left / GB:,.1f} GB {bytes_where}. {detail}")
    if available_files:
        files_left, files_where = min(available_files, key=lambda a: a[0])
        if needed_files > files_left:
            return CheckResult(PROBLEM, f"Too many files for {target}: {needed_files:,} files "
                                        f"needed, {files_left:,} {files_where}. {detail}")
    if needed_bytes and needed_bytes * (1 + HEADROOM) > bytes_left:
        return CheckResult(WARNING, f"Enough space in {target}, but little room to spare: "
                                    f"{detail}")
    return CheckResult(OK, f"Enough space in {target}: {detail}")


def unreadable_parents(path):
    """Parent directories of path (existing ones only) that other users
    can't pass through (no o+x), each with the command that fixes it.
    Nothing is changed.
    """
    found = []
    current = os.path.dirname(os.path.abspath(path))
    while True:
        # Check each existing parent's "others may enter" bit
        if os.path.isdir(current) and not os.stat(current).st_mode & 0o001:
            found.append((current, f"chmod o+x {current}"))
        parent = os.path.dirname(current)
        if parent == current:
            break
        current = parent
    found.reverse()
    return found
