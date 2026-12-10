"""The questions `emu setup` asks in a terminal.

Whatever wasn't given as an option is asked for, in order: install
directory, inputs root, batch system and, for PBS, the #PBS lines every
user's jobs get, the default walltime and the front end. Each location
is checked as it is entered (write access; space for the inputs) and
can be replaced. Then the Singularity images EMU's tools run in (MITgcm
and tools), each checked by its labels; either can be skipped (a
download-only install needs neither). On an update the saved settings are shown and kept
unless the user wants to change them. Finally the equivalent full
command is shown and the user confirms.

The answers are stored back into the parsed options, so the install
itself (emu.setup.install) runs exactly as with options only.
"""

import json
import os
import shlex
import shutil

from emu.settings import IMAGE_KINDS, SITE_FILE, WALLTIME, SettingsError
from emu.setup import checks, install, record

BALLASTRC = "/etc/ballastrc"
DEFAULT_WALLTIME = "24:00:00"


class NotConfirmed(Exception):
    """The user chose not to install."""


def _ask(ask, question, default=None):
    """One question; Enter gives the default (shown in brackets)."""
    shown = f" [{default}]" if default not in (None, "") else ""
    answer = ask(f"{question}{shown} > ").strip()
    return answer or (default or "")


def _yes(ask, question, default=True):
    """A yes/no question; Enter gives the default."""
    hint = "[Y/n]" if default else "[y/N]"
    while True:
        answer = ask(f"{question} {hint} > ").strip().lower()
        if not answer:
            return default
        if answer in ("y", "yes"):
            return True
        if answer in ("n", "no"):
            return False


def detect_batch(which=shutil.which):
    """'pbs' if qsub is on PATH, else 'none'."""
    return "pbs" if which("qsub") else "none"


def detect_front_end(path=BALLASTRC):
    """'pfe' at NAS (where /etc/ballastrc lists pfe hosts), else None."""
    try:
        with open(path) as f:
            return "pfe" if any(line.startswith("hosts_pfe") for line in f) else None
    except OSError:
        return None


def ask_prefix(ask, out, default, source):
    """The install directory: new, empty, or an existing install."""
    while True:
        path = os.path.abspath(os.path.expanduser(
            _ask(ask, "Install directory (every user runs EMU from here)?", default)))
        if os.path.isdir(path) and os.listdir(path) and \
                not os.path.exists(os.path.join(path, SITE_FILE)):
            out(f"  {path} is not empty and is not an EMU install. Choose a new or empty "
                "directory, or an existing install to update.")
            continue
        result = checks.check_writable(path)
        if result.level == checks.PROBLEM:
            out(f"  {result.message} Choose another directory.")
            continue
        # Room for the program files (an update keeps both copies a moment)
        space = checks.check_space(path, *(2 * n for n in install.tree_size(source)))
        if space.level == checks.PROBLEM:
            out(f"  {space.message} Choose another directory.")
            continue
        return path


def ask_inputs_root(ask, out, default, needed):
    """The inputs root: writable; on too little space the user may
    enter another directory or keep this one.
    """
    while True:
        path = os.path.abspath(os.path.expanduser(
            _ask(ask, "Directory for input files (each release gets a subdirectory)?", default)))
        result = checks.check_writable(path)
        if result.level == checks.PROBLEM:
            out(f"  {result.message} Choose another directory.")
            continue
        space = checks.check_space(path, *needed)
        if space.level == checks.OK:
            out(f"  {space.message}")
            return path
        out(f"  {space.message}")
        out("  (That's the space for every tool's inputs; fetching only some tools needs less.)")
        while True:
            choice = ask("  1) Enter another directory  2) Keep this one [1] > ").strip()
            if choice in ("", "1", "2"):
                break
        if choice == "2":
            return path


def ask_batch(ask, out, default):
    """'pbs' or 'none'."""
    out("Batch system for jobs (e.g. a PBS download job at NAS):\n"
        "  1) PBS (qsub)\n"
        "  2) none: everything runs in the terminal (screen sessions)")
    numbers = {"pbs": "1", "none": "2"}
    while True:
        answer = ask(f"Choice [{numbers[default]}] > ").strip() or numbers[default]
        if answer in ("1", "2"):
            return "pbs" if answer == "1" else "none"
        out("  Please enter 1 or 2.")


def ask_directives(ask, out, current):
    """The #PBS lines for every user's jobs, one per answer; Enter on
    an empty line finishes (keeping current lines if none are entered).
    """
    out("#PBS lines every user's jobs get (system settings, e.g. "
        "-l select=1:ncpus=40:model=cas_ait, -q long).\n"
        "Personal ones such as -W group_list=... are asked of each user later, not here.")
    if current:
        out("Current lines:\n" + "\n".join(f"  #PBS {line}" for line in current))
        if _yes(ask, "Keep these?"):
            return list(current)
    lines = []
    while True:
        line = ask("#PBS line (Enter when done) > ").strip()
        if not line:
            return lines
        if line.startswith("#PBS"):
            line = line[len("#PBS"):].strip()
        lines.append(line)


def ask_walltime(ask, out, default):
    """The default job walltime, HH:MM:SS."""
    while True:
        answer = _ask(ask, "Default walltime for batch jobs (HH:MM:SS)?", default)
        if WALLTIME.match(answer):
            return answer
        out("  Please give hours:minutes:seconds, e.g. 24:00:00.")


def ask_front_end(ask, out, default):
    """The host batch jobs reach the internet through, or None."""
    out("Do compute nodes need to go through a front end to reach the internet? "
        "(At NAS: pfe.)")
    answer = _ask(ask, "Front-end host (Enter for none)" if not default
                  else "Front-end host ('none' for none)?", default)
    return None if answer in ("", "none") else answer


IMAGE_NAMES = {"mitgcm": "MITgcm image (emu-mitgcm-*.sif)",
               "tools": "Tools image (emu-tools-*.sif)"}


def ask_image(ask, out, kind, default, releases):
    """One image's path, checked by its labels (asked again if wrong),
    or None when skipped (Enter with no saved image, or 'none').
    """
    while True:
        prompt = (f"{IMAGE_NAMES[kind]} ('none' to skip)?" if default
                  else f"{IMAGE_NAMES[kind]} (Enter to skip)")
        answer = _ask(ask, prompt, default)
        if answer in ("", "none"):
            return None
        try:
            return install.check_image(answer, kind, releases)
        except install.SetupError as error:
            out(f"  {error}. Give another path, or skip.")


def show_site(out, site, path):
    """Print saved site settings."""
    batch = site.get("batch", {})
    out(f"Saved site settings ({path}):")
    out(f"  inputs root:   {site.get('inputs_root')}")
    out(f"  python:        {site.get('python')}")
    out(f"  batch system:  {batch.get('system', 'none')}")
    if batch.get("system") == "pbs":
        for line in batch.get("directives", []):
            out(f"  #PBS {line}")
        out(f"  walltime:      {batch.get('walltime') or '(none)'}")
        out(f"  front end:     {batch.get('front_end') or '(none)'}")
    out(f"  runner:        {site.get('runner') or '(none)'}")
    for kind in IMAGE_KINDS:
        out(f"  {kind} image:".ljust(17) + (site.get("images", {}).get(kind) or "(none)"))


def built_command(args):
    """The `emu setup` command that does the same without questions."""
    parts = ["emu", "setup", "--source", args.source, "--prefix", args.prefix]
    if args.inputs_root:
        parts += ["--inputs-root", args.inputs_root]
    if args.python:
        parts += ["--python", args.python]
    if args.batch:
        parts += ["--batch", args.batch]
    for line in args.pbs_directive or []:
        parts += ["--pbs-directive", line]
    if args.walltime:
        parts += ["--walltime", args.walltime]
    if args.front_end:
        parts += ["--front-end", args.front_end]
    if args.runner:
        parts += ["--runner", args.runner]
    if args.mitgcm_image:
        parts += ["--mitgcm-image", args.mitgcm_image]
    if args.tools_image:
        parts += ["--tools-image", args.tools_image]
    if args.allow_dirty:
        parts.append("--allow-dirty")
    return shlex.join(parts + ["--yes"])


def ask_setup(args, ask=None, out=print):
    """Ask for whatever the options didn't give, store the answers in
    args, show the full command and ask to go ahead (NotConfirmed if
    not). Errors that would stop the install anyway (uncommitted
    changes, not ECCO-EIS) are raised before any question.
    """
    ask = ask or (lambda prompt: input(prompt))  # looked up when called (tests replace it)
    source = os.path.abspath(args.source)
    args.source = source
    out("\nEMU setup: install EMU for every user of this system\n")

    # Stop at once if the checkout can't be installed
    version = record.source_version(source)
    if version.dirty and not args.allow_dirty:
        raise install.SetupError(
            f"{source} has uncommitted changes ({', '.join(version.changed[:5])}). Commit "
            "them first, or use --allow-dirty to install the last commit anyway.")
    releases = install.source_releases(source)
    out(f"Installing from {source} (EMU {version.version}).\n")

    # Install directory, and whether it is an update
    if args.prefix is None:
        args.prefix = ask_prefix(ask, out, os.path.join(os.path.dirname(source), "emu"), source)
    args.prefix = os.path.abspath(args.prefix)
    site_path = os.path.join(args.prefix, SITE_FILE)
    existing = None
    if os.path.exists(site_path):
        try:
            with open(site_path) as f:
                existing = json.load(f)
        except (OSError, json.JSONDecodeError) as error:
            raise SettingsError(f"Can't read {site_path}: {error}") from None
        if not isinstance(existing, dict):
            raise SettingsError(f"{site_path} must be a JSON object ({{...}})")
        out(f"\n{args.prefix} is an EMU install: it will be updated.")
        show_site(out, existing, site_path)
        if _yes(ask, "Keep these settings?"):
            out(f"\nThis is the same as running:\n  {built_command(args)}\n")
            if not _yes(ask, "Update now?"):
                raise NotConfirmed()
            return
    saved = existing or {}
    saved_batch = saved.get("batch", {})

    # Inputs root
    if args.inputs_root is None:
        needed = install.release_size(source, releases)
        default = saved.get("inputs_root") or os.path.join(os.path.dirname(args.prefix),
                                                           "emu_inputs")
        out("")
        args.inputs_root = ask_inputs_root(ask, out, default, needed)

    # Batch system and, for PBS, its settings
    if args.batch is None:
        out("")
        args.batch = ask_batch(ask, out, saved_batch.get("system") or detect_batch())
    if args.batch == "pbs":
        if args.pbs_directive is None:
            out("")
            args.pbs_directive = ask_directives(ask, out, saved_batch.get("directives", []))
        if args.walltime is None:
            args.walltime = ask_walltime(ask, out, saved_batch.get("walltime") or DEFAULT_WALLTIME)
        if args.front_end is None:
            out("")
            default = saved_batch.get("front_end") or detect_front_end()
            args.front_end = ask_front_end(ask, out, default) or "none"

    # The Singularity images (skippable); a saved image skipped is removed
    kinds = [k for k in IMAGE_KINDS if getattr(args, f"{k}_image") is None]
    if kinds:
        out("\nThe Singularity images EMU's tools run in (skip them for a download-only "
            "install):")
    for kind in kinds:
        saved_image = saved.get("images", {}).get(kind)
        chosen = ask_image(ask, out, kind, saved_image, list(releases))
        if chosen is not None:
            setattr(args, f"{kind}_image", chosen)
        elif saved_image:
            setattr(args, f"{kind}_image", "none")

    # The full command, then go ahead
    out(f"\nThis is the same as running:\n  {built_command(args)}\n")
    if not _yes(ask, "Update now?" if existing else "Install now?"):
        raise NotConfirmed()
