"""`emu setup`: install EMU once for every user of a system, or update an
install.

The maintainer runs it from an ECCO-EIS git checkout. It copies that
checkout's last commit into the install directory (`<prefix>`), writes
the `emu` command and the site settings, and appends a line to the
install record:

    <prefix>/
    ├── bin/emu               sh wrapper running the installed copy
    ├── ECCO-EIS/             `git archive` of the checkout (+ VERSION), precompiled
    ├── site.json             site settings (emu.settings)
    └── install_record.txt    one line per install/update (emu.setup.record)

Everything in the install is made readable by all; other users only add
<prefix>/bin to their PATH. On the inputs root, only directories setup
creates itself are opened up; existing input files are never changed.

Running it again on an existing install updates it: the site settings
are kept (options given override them, and the changes are shown), and
the new copy replaces the old one only once it is complete.
"""

import json
import os
import pwd
import shlex
import shutil
import socket
import subprocess
import sys

from emu.inputs.fetch import LOCK_FILE
from emu.inputs.manifest import parse_inventory
from emu.settings import IMAGE_KINDS, SITE_FILE, SettingsError, parse_site
from emu.setup import checks, record

TREE = "ECCO-EIS"
RECORD_FILE = "install_record.txt"
MIN_PYTHON = (3, 9)


class SetupError(Exception):
    """Setup can't go on; the message says why."""


# ---- the source checkout ----

def source_releases(source):
    """{name: release.json data} for every release in the source tree."""
    releases_dir = os.path.join(source, "python", "emu", "releases")
    if not os.path.isdir(releases_dir):
        raise SetupError(f"{source} doesn't look like ECCO-EIS (no python/emu/releases)")
    found = {}
    for name in sorted(os.listdir(releases_dir)):
        path = os.path.join(releases_dir, name, "release.json")
        if os.path.isfile(path):
            with open(path) as f:
                found[name] = json.load(f)
    return found


def tree_size(source):
    """(bytes, files) of the source's last commit, as `git archive` will copy it."""
    result = subprocess.run(["git", "-C", source, "ls-tree", "-r", "-l", "HEAD"],
                            capture_output=True, text=True)
    if result.returncode != 0:
        raise SetupError(f"git ls-tree failed in {source}: {result.stderr.strip()}")
    sizes = [int(fields[3]) for fields in (line.split(None, 4) for line in result.stdout.splitlines())
             if len(fields) > 3 and fields[3].isdigit()]
    return sum(sizes), len(sizes)


def release_size(source, releases):
    """(bytes, files) of every release's inputs, from the source's inventories."""
    total_bytes = total_files = 0
    for data in releases.values():
        inventory = data.get("inventory_path", "")
        if not os.path.isabs(inventory):
            inventory = os.path.join(source, inventory)
        try:
            entries = parse_inventory(inventory)
        except (OSError, ValueError):
            continue  # a missing inventory only makes the estimate smaller
        total_bytes += sum(e.size for e in entries)
        total_files += len(entries)
    return total_bytes, total_files


def unpack_source(source, destination):
    """Copy the source's last commit into destination (a new directory)."""
    os.makedirs(destination)
    archive = subprocess.Popen(["git", "-C", source, "archive", "--format=tar", "HEAD"],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    untar = subprocess.run(["tar", "-x", "-f", "-", "-C", destination], stdin=archive.stdout,
                           capture_output=True, text=True)
    archive.stdout.close()
    archive_err = archive.stderr.read().decode(errors="replace")
    archive.wait()
    if archive.returncode != 0:
        raise SetupError(f"git archive failed in {source}: {archive_err.strip()}")
    if untar.returncode != 0:
        raise SetupError(f"unpacking into {destination} failed: {untar.stderr.strip()}")


# ---- the chosen Python ----

def python_version(python):
    """The version text of the given python3, which must be 3.9 or later."""
    try:
        result = subprocess.run(
            [python, "-I", "-c", "import sys; print('%d.%d.%d' % sys.version_info[:3])"],
            capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as error:
        raise SetupError(f"Can't run {python}: {error}") from None
    version = result.stdout.strip()
    if result.returncode != 0 or not version:
        raise SetupError(f"Can't run {python}: {result.stderr.strip()}")
    if tuple(int(n) for n in version.split(".")[:2]) < MIN_PYTHON:
        raise SetupError(f"{python} is Python {version}; EMU needs "
                         f"{'.'.join(map(str, MIN_PYTHON))} or later")
    return version


# ---- the Singularity images ----

def image_labels(path, singularity=None):
    """{label: value} of a Singularity image, from `singularity inspect --labels`."""
    # Find singularity on PATH (looked up when called, so tests can fake it)
    singularity = singularity or shutil.which("singularity")
    if not singularity:
        raise SetupError(f"singularity is not on PATH, so the image {path} can't be checked")
    # Run inspect; its lines are `key: value`
    try:
        result = subprocess.run([singularity, "inspect", "--labels", path],
                                capture_output=True, text=True, timeout=300)
    except (OSError, subprocess.SubprocessError) as error:
        raise SetupError(f"Can't run {singularity} inspect on {path}: {error}") from None
    if result.returncode != 0:
        raise SetupError(f"singularity inspect --labels {path} failed: "
                         f"{result.stderr.strip()}")
    labels = {}
    for line in result.stdout.splitlines():
        key, sep, value = line.partition(":")
        if sep:
            labels[key.strip()] = value.strip()
    return labels


def check_image(path, kind, releases):
    """Check that path is an EMU image of the given kind (mitgcm or
    tools) for one of the releases; return its absolute path.
    """
    # The file itself
    path = os.path.abspath(os.path.expanduser(path))
    if not os.path.isfile(path):
        raise SetupError(f"the {kind} image {path} doesn't exist (or isn't a file)")
    # Its labels: the image kind and the release it was built for
    labels = image_labels(path)
    found = labels.get("org.ecco.emu.image")
    if found != kind:
        raise SetupError(f"{path} is not an EMU {kind} image (label org.ecco.emu.image is "
                         f"{found or '(missing)'}, not {kind})")
    release = labels.get("org.ecco.emu.release")
    if release not in releases:
        raise SetupError(f"{path} is for release {release or '(missing)'}, not one this EMU "
                         f"has ({', '.join(releases)}) (label org.ecco.emu.release)")
    return path


# ---- what gets written ----

def wrapper_text(prefix, python):
    """bin/emu: run the installed copy with the site's Python, isolated
    from the user's environment (-I: no PYTHONPATH, no user
    site-packages, and the current directory isn't searched, so an
    `emu/` folder there can't shadow the package).
    """
    package_root = os.path.join(prefix, TREE, "python")
    code = (f"import sys; sys.path.insert(0, {package_root!r}); "
            "from emu.cli import main; sys.exit(main())")
    return ("#!/bin/sh\n"
            "# The EMU command of this install (written by `emu setup`)\n"
            f"EMU_HOME={shlex.quote(prefix)}; export EMU_HOME\n"
            f"exec {shlex.quote(python)} -I -c {shlex.quote(code)} \"$@\"\n")


def _write_file(path, text, mode):
    """Write text to path through a temporary file, then rename it into place."""
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "w") as f:
        f.write(text)
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def open_to_all(top):
    """chmod -R a+rX: everything readable, directories and executables
    enterable/runnable, by everyone (write permissions unchanged).
    """
    uid = os.getuid()

    def widen(path):
        # Only files this user owns and that still lack the bits (another
        # maintainer's files can't be chmodded, and needn't be)
        st = os.lstat(path)
        if os.path.islink(path):
            return
        extra = 0o444
        if os.path.isdir(path) or st.st_mode & 0o111:
            extra |= 0o111
        if st.st_mode & extra != extra and st.st_uid == uid:
            os.chmod(path, st.st_mode | extra)
    widen(top)
    for directory, subdirs, files in os.walk(top):
        for name in subdirs + files:
            widen(os.path.join(directory, name))


def make_input_dirs(inputs_root, release_names):
    """Create the inputs root and one directory per release where
    missing, open to all; existing directories are left as they are.
    Return the directories created.
    """
    created = []
    for path in [inputs_root] + [os.path.join(inputs_root, n) for n in release_names]:
        if not os.path.exists(path):
            os.makedirs(path)
            os.chmod(path, 0o755)
            created.append(path)
    return created


def running_fetches(inputs_root):
    """(directory, pid, host) for each fetch lock under the inputs root
    that may still be live: on this host only if its process exists; a
    lock from another host can't be checked, so it counts.
    """
    found = []
    try:
        names = sorted(os.listdir(inputs_root))
    except OSError:
        return found
    for name in names:
        lock = os.path.join(inputs_root, name, LOCK_FILE)
        try:
            with open(lock) as f:
                holder = json.load(f)
        except (OSError, ValueError):
            continue
        pid, host = holder.get("pid"), holder.get("host")
        if host == socket.gethostname():
            try:
                os.kill(int(pid), 0)
            except (OSError, TypeError, ValueError):
                continue  # no such process: a stale lock
        found.append((os.path.join(inputs_root, name), pid, host))
    return found


# ---- site settings ----

def site_from_options(args, existing, releases=()):
    """The site settings dict: the existing install's (for an update)
    with the given options applied, or the options alone (fresh).
    Images given are checked against the releases (their labels).
    Returns (settings, [(key, old, new), ...] changes).
    """
    site = json.loads(json.dumps(existing)) if existing else {}
    batch = site.setdefault("batch", {"system": "none"})
    before = json.loads(json.dumps(site))

    # Options given on the command line replace what's there
    if args.inputs_root is not None:
        site["inputs_root"] = os.path.abspath(args.inputs_root)
    if args.python is not None:
        site["python"] = args.python
    elif "python" not in site:
        site["python"] = default_python()
    if args.batch is not None:
        batch["system"] = args.batch
    if args.pbs_directive is not None:
        batch["directives"] = list(args.pbs_directive)
    if args.walltime is not None:
        batch["walltime"] = args.walltime
    if args.front_end is not None:
        if args.front_end == "none":
            batch.pop("front_end", None)
        else:
            batch["front_end"] = args.front_end

    # Runner and images ('none' removes an image); an image implies singularity
    if args.runner is not None:
        site["runner"] = args.runner
    for kind in IMAGE_KINDS:
        given = getattr(args, f"{kind}_image")
        if given is None:
            continue
        images = site.setdefault("images", {})
        if given == "none":
            images.pop(kind, None)
        else:
            images[kind] = check_image(given, kind, releases)
            site.setdefault("runner", "singularity")
    if site.get("images") == {}:
        del site["images"]

    # What changed, for showing on an update
    changes = []
    for key in ("inputs_root", "python"):
        if before.get(key) != site.get(key):
            changes.append((key, before.get(key), site.get(key)))
    for key in ("system", "directives", "walltime", "front_end"):
        if before["batch"].get(key) != batch.get(key):
            changes.append((f"batch.{key}", before["batch"].get(key), batch.get(key)))
    if before.get("runner") != site.get("runner"):
        changes.append(("runner", before.get("runner"), site.get("runner")))
    for kind in IMAGE_KINDS:
        old, new = before.get("images", {}).get(kind), site.get("images", {}).get(kind)
        if old != new:
            changes.append((f"images.{kind}", old, new))
    return site, changes


def default_python():
    """The python3 running `emu setup`, or, when that is a virtual
    environment's (often in someone's home directory), the Python the
    environment was made from, so the install doesn't depend on it.
    """
    if sys.prefix != sys.base_prefix:
        version = f"python{sys.version_info[0]}.{sys.version_info[1]}"
        for name in (version, "python3"):
            candidate = os.path.join(sys.base_prefix, "bin", name)
            if os.access(candidate, os.X_OK):
                return candidate
    return sys.executable


# ---- setup ----

def run_setup(args, out=print, err=None):
    """`emu setup`: returns the exit code (0 done, 2 not done)."""
    err = err or (lambda text: print(text, file=sys.stderr))
    try:
        _setup(args, out)
    except (SetupError, SettingsError, record.VersionError) as error:
        err(f"emu setup: {error}")
        return 2
    except OSError as error:
        err(f"emu setup: {error.filename or 'a file'}: {error.strerror}")
        return 2
    except (ValueError, KeyError) as error:
        err(f"emu setup: a release definition in the source is malformed: {error}")
        return 2
    return 0


def _setup(args, out):
    source = os.path.abspath(args.source)
    if args.prefix is None:
        raise SetupError("give the install directory with --prefix")
    prefix = os.path.abspath(args.prefix)
    site_path = os.path.join(prefix, SITE_FILE)

    # Fresh install or update? An existing non-empty directory must be an install
    updating = os.path.exists(site_path)
    if not updating and os.path.isdir(prefix) and os.listdir(prefix):
        raise SetupError(f"{prefix} exists, is not empty and is not an EMU install "
                         f"(no {SITE_FILE}); choose a new or empty directory")
    existing = None
    if updating:
        with open(site_path) as f:
            try:
                existing = json.load(f)
            except json.JSONDecodeError as error:
                raise SettingsError(f"{site_path} is not valid JSON: {error}") from None
        if not isinstance(existing, dict):
            raise SettingsError(f"{site_path} must be a JSON object ({{...}})")
    elif args.inputs_root is None:
        raise SetupError("give the directory for input files with --inputs-root")

    # The source: a clean git checkout (unless --allow-dirty)
    version = record.source_version(source)
    if version.dirty and not args.allow_dirty:
        shown = ", ".join(version.changed[:5]) + (" ..." if len(version.changed) > 5 else "")
        raise SetupError(f"{source} has uncommitted changes ({shown}). The install copies the "
                         "last commit, so commit them first, or use --allow-dirty to install "
                         "the last commit anyway.")
    releases = source_releases(source)

    # Site settings: checked in full before anything is written
    site, changes = site_from_options(args, existing, list(releases))
    parse_site(site, site_path)
    py_version = python_version(site["python"])
    inputs_root = site["inputs_root"]

    # Locations: writable, enough room (install: must fit; inputs: warn)
    for path in (prefix, inputs_root):
        result = checks.check_writable(path)
        if result.level == checks.PROBLEM:
            raise SetupError(result.message)
    needed = tree_size(source)
    result = checks.check_space(prefix, needed[0] * 2, needed[1] * 2)
    if result.level == checks.PROBLEM:
        raise SetupError(result.message)
    result = checks.check_space(inputs_root, *release_size(source, releases))
    if result.level != checks.OK:
        out(f"Note: {result.message}")
        out("      (That's the space for every tool's inputs; fetching only some tools "
            "needs less.)")

    # Show what is kept or changed on an update
    if updating:
        out(f"Updating the EMU install in {prefix} to {version.version}.")
        if changes:
            out("Changing the site settings:")
            for key, old, new in changes:
                out(f"  {key}: {_show(old)} -> {_show(new)}")
        else:
            out(f"Keeping the site settings in {site_path}.")
    else:
        out(f"Installing EMU {version.version} in {prefix}.")

    # A fetch running from this install would have its code swapped
    # underneath it: say so (and stop, without questions)
    if updating:
        running = running_fetches(inputs_root)
        if running:
            listed = "; ".join(f"{d} (pid {pid} on {host})" for d, pid, host in running)
            if args.yes:
                raise SetupError(f"a fetch may be running from this install: {listed}. Wait "
                                 "for it to end (or stop it), then update.")
            out(f"Warning: a fetch may be running from this install: {listed}. Updating "
                "now may make it fail; it can be started again afterwards.")

    # Unpack the new copy beside the old one; on failure the old one stays
    os.makedirs(prefix, exist_ok=True)
    tree = os.path.join(prefix, TREE)
    new_tree, old_tree = tree + ".new", tree + ".old"
    for leftover in (new_tree, old_tree):
        shutil.rmtree(leftover, ignore_errors=True)
    try:
        unpack_source(source, new_tree)
        _write_file(os.path.join(new_tree, record.VERSION_FILE), version.version + "\n", 0o644)
        compiled = subprocess.run([site["python"], "-I", "-m", "compileall", "-q",
                                   os.path.join(new_tree, "python")],
                                  capture_output=True, text=True)
        if compiled.returncode != 0:
            raise SetupError(f"precompiling failed: {compiled.stdout}{compiled.stderr}".strip())
        open_to_all(new_tree)
    except BaseException:
        shutil.rmtree(new_tree, ignore_errors=True)
        raise

    # Swap the new copy in (not atomic: a job starting in between may fail)
    if os.path.exists(tree):
        os.rename(tree, old_tree)
    os.rename(new_tree, tree)
    shutil.rmtree(old_tree, ignore_errors=True)

    # The emu command and the site settings
    os.makedirs(os.path.join(prefix, "bin"), exist_ok=True)
    _write_file(os.path.join(prefix, "bin", "emu"), wrapper_text(prefix, site["python"]), 0o755)
    _write_file(site_path, json.dumps(site, indent=2) + "\n", 0o644)

    # The install record (before anything that could still fail)
    record.append_record(
        os.path.join(prefix, RECORD_FILE), action="update" if updating else "install",
        user=pwd.getpwuid(os.getuid()).pw_name, host=socket.gethostname(),
        version=version.version, releases=list(releases), prefix=prefix,
        python=f"{py_version} ({site['python']})", source=source)
    open_to_all(prefix)

    # The inputs root: only directories created here are opened up
    created = make_input_dirs(inputs_root, list(releases))

    # How users get at it, and anything that still blocks them
    out(f"Done: EMU {version.version} is installed in {prefix}.")
    for path in created:
        out(f"Created {path}")
    out("Users add the EMU command to their PATH:")
    out(f"  bash:      export PATH={prefix}/bin:$PATH")
    out(f"  csh/tcsh:  setenv PATH {prefix}/bin:$PATH")
    blocked = checks.unreadable_parents(os.path.join(prefix, "x"))
    blocked += [b for b in checks.unreadable_parents(os.path.join(inputs_root, "x"))
                if b not in blocked]
    if blocked:
        out("Other users can't reach the install or the inputs until these directories "
            "let them through:")
        for _, command in blocked:
            out(f"  {command}")


def _show(value):
    if value is None:
        return "(none)"
    if isinstance(value, list):
        return "[" + ", ".join(value) + "]"
    return str(value)
