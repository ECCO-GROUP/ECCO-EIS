"""The EMU version of a checkout or install, and the install record.

The version is `git describe --tags --always --dirty` of the ECCO-EIS
checkout being installed (e.g. v1.2a-ref-29-g7ec5142), written to the
install's ECCO-EIS/VERSION. "Dirty" means changes to tracked files only,
as git's --dirty does; untracked files don't count.

The install record, <prefix>/install_record.txt, gets one tab-separated
line per install or update and is never rewritten, so it keeps the
install's history:

    2026-12-05T10:15:02-0800  install  user=me  host=pfe22  version=...
    release=v4r4-llc90-flux  prefix=...  python=3.9.12 (/usr/bin/python3)  source=...
"""

import os
import subprocess
import time

VERSION_FILE = "VERSION"


class VersionError(Exception):
    """The version of a source tree can't be determined."""


class SourceVersion:
    """A checkout's version, and whether (and where) it has changes."""

    def __init__(self, version, dirty, changed):
        self.version = version
        self.dirty = dirty
        self.changed = changed


def _git(source, *args):
    return subprocess.run(["git", "-C", source] + list(args), capture_output=True, text=True)


def source_version(source):
    """The SourceVersion of the git checkout at source."""
    # Is it a git checkout at all?
    if _git(source, "rev-parse", "--git-dir").returncode != 0:
        raise VersionError(f"{source} is not a git checkout")

    # Changed tracked files (staged or not), as `git describe --dirty` sees them
    status = _git(source, "status", "--porcelain", "--untracked-files=no")
    if status.returncode != 0:
        raise VersionError(f"git status failed in {source}: {status.stderr.strip()}")
    changed = [line[3:] for line in status.stdout.splitlines() if line.strip()]

    # The version name: nearest tag, commits since, commit, -dirty
    describe = _git(source, "describe", "--tags", "--always", "--dirty")
    if describe.returncode != 0:
        raise VersionError(f"git describe failed in {source}: {describe.stderr.strip()}")
    return SourceVersion(describe.stdout.strip(), bool(changed), changed)


def installed_version(tree):
    """The version written into an installed ECCO-EIS tree, or None."""
    try:
        with open(os.path.join(tree, VERSION_FILE)) as f:
            return f.read().strip() or None
    except OSError:
        return None


def _clean(value):
    # Tabs or newlines in a value would break the one-line, tab-separated format
    return " ".join(str(value).split())


def append_record(path, action, user, host, version, releases, prefix, python, source,
                  when=None):
    """Append one line to the install record at path (readable by all)."""
    when = when or time.strftime("%Y-%m-%dT%H:%M:%S%z")
    fields = [when, action, f"user={user}", f"host={host}", f"version={version}",
              f"release={','.join(releases)}", f"prefix={prefix}", f"python={python}",
              f"source={source}"]
    line = "\t".join(_clean(field) for field in fields) + "\n"

    # One append; the file is made readable by everyone whatever the umask
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
    try:
        os.write(fd, line.encode())
    finally:
        os.close(fd)
    if os.stat(path).st_uid == os.getuid():  # another maintainer's file: leave its mode
        os.chmod(path, 0o644)
