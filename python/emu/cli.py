"""Command-line entry point for the emu package (`emu` console script).

    emu inputs fetch --dir DIR (--tools samp,trc | --all) [options]
    emu inputs status --dir DIR [--tools ...]   (reports progress; changes nothing)
    emu setup ...                               (install or update EMU)
    emu run samp [--answers FILE] [--input-dir DIR]

Exit codes: 0 everything in place; 1 some files failed or weren't
attempted (listed, and written to DIR/fetch_failures.txt); 2 usage,
credential, connection or lock errors. For `emu run`: 0 done (or the
job written/submitted), 1 the tool stopped or failed (incl. Ctrl-C),
2 it couldn't start (no install, runner or image, a refused directory,
emu.lock held, a bad answers file or option, qsub failed).
"""

import argparse
import base64
import os
import pwd
import shlex
import shutil
import sys
import urllib.error
import urllib.request
from pathlib import Path

from emu import __version__
from emu.inputs.fetch import (EXIT_FAILURES, EXIT_OK, FAILURES_FILE, POSTPROCESS_FAILED,
                              POSTPROCESS_LOG, STATE_FILE, parse_duration, VERIFY_FAILURES_FILE, postprocess,
                              fetch, verify)
from emu.inputs import session
from emu.inputs.submit import (SubmitError, ask_personal_lines, keep_personal_lines,
                               prepare_job, submit)
from emu.inputs.progress import PROGRESS_LOG
from emu.inputs.manifest import UnknownToolError, parse_inventory, select_entries, to_url
from emu.inputs.state import FetchState, LockHeldError
from emu.inputs.status import collect_status, format_status
from emu.inputs.tls import candidate_openers, cert_help, is_cert_error
from emu.releases import ReleaseNotFoundError, load_release
from emu.run import steps as run_steps
from emu.run.answers import Answers, AnswersError
from emu.run.runner import RunnerError, SingularityRunner
from emu.run.schedulers import DirectScheduler, JobFailed, PbsScheduler, SchedulerError
from emu.settings import SettingsError, default_input_dir, load_personal, load_site
from emu.setup import checks
from emu.setup.guided import NotConfirmed, ask_setup
from emu.setup.install import SetupError, check_image, run_setup
from emu.setup.record import VersionError, installed_version
from emu.tools import ToolAbort
from emu.tools import samp as samp_tool

EXIT_USAGE = 2
# A tool stopped or failed (its own abort, a program or the job failed)
EXIT_TOOL_FAILED = 1

# The tools of `emu run`, by name
RUN_TOOLS = {"samp": samp_tool}
# The release `emu run` runs (the only one so far)
RUN_RELEASE = "v4r4-llc90-flux"
# The lock emu.sh uses, in the directory it runs in
LOCK_FILE = "emu.lock"

ENV_USER = "EMU_EARTHDATA_USER"
ENV_PASSWORD = "EMU_WEBDAV_PASSWORD"

# ECCO-EIS repo root, which inventory_path in release.json is relative to
REPO_ROOT = Path(__file__).resolve().parents[2]


def _positive_int(text):
    # argparse type: an integer >= 1
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError(f"must be at least 1, got {value}")
    return value


def _duration(text):
    """argparse type for --time-limit: a duration, kept as given."""
    try:
        parse_duration(text)
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error))
    return text


def _non_negative_number(text):
    # argparse type: a number >= 0
    value = float(text)
    if value < 0:
        raise argparse.ArgumentTypeError(f"must not be negative, got {text}")
    return value


def _tool_list(text):
    # argparse type: "samp,trc" -> ["samp", "trc"]
    return [t.strip() for t in text.split(",") if t.strip()]


def _interactive():
    """Whether someone is at a terminal to answer questions."""
    return sys.stdin.isatty() and sys.stdout.isatty()


def _can_prompt():
    """Whether a credential prompt can be answered (stdin is a terminal)."""
    return sys.stdin.isatty()


class CredentialsError(Exception):
    """Credentials are missing and can't be asked for."""


def version_text(environ=None):
    """What `emu --version` prints: the package version and, for an
    install, the EMU version it was installed from.
    """
    environ = os.environ if environ is None else environ
    text = f"emu {__version__}"
    home = environ.get("EMU_HOME")
    if home:
        installed = installed_version(os.path.join(home, "ECCO-EIS"))
        if installed:
            text += f" (EMU {installed}, installed in {home})"
    return text


class _VersionAction(argparse.Action):
    """--version: print version_text() as is (argparse's own version
    action rewraps it, breaking long install paths) and exit.
    """

    def __call__(self, parser, namespace, values, option_string=None):
        print(version_text())
        parser.exit()


def build_parser(guided=False):
    # Top level: `emu inputs fetch|status`. With guided=True (a terminal),
    # --dir and --tools/--all may be left out and are asked for instead.
    parser = argparse.ArgumentParser(prog="emu", description="EMU orchestration tool")
    parser.add_argument("--version", action=_VersionAction, nargs=0,
                        help="show the emu and EMU versions and exit")
    subparsers = parser.add_subparsers(dest="command")

    inputs = subparsers.add_parser("inputs", help="manage EMU input downloads")
    inputs_sub = inputs.add_subparsers(dest="inputs_command")

    # `emu inputs fetch`
    fetch_p = inputs_sub.add_parser(
        "fetch", help="download EMU input files, resuming and verifying md5s",
        description="Download EMU input files. Run in a terminal without --dir or "
                    "--tools/--all to be asked for them.")
    fetch_p.add_argument("--dir",
                         help="EMU input directory (emu_input_dir); created if missing "
                              "(default for an install: <inputs root>/<release>)")
    which = fetch_p.add_mutually_exclusive_group(required=not guided)
    which.add_argument("--tools", type=_tool_list, metavar="TOOL[,TOOL...]",
                       help="fetch only the files these EMU tools need, e.g. samp,trc")
    which.add_argument("--all", action="store_true", help="fetch every input file")
    fetch_p.add_argument("--release", default="v4r4-llc90-flux",
                         help="ECCO release to fetch (default: %(default)s)")
    fetch_p.add_argument("--jobs", type=_positive_int, default=8,
                         help="downloads in progress at once (default: %(default)s)")
    fetch_p.add_argument("--tries", type=_positive_int, default=5,
                         help="attempts per file (default: %(default)s)")
    fetch_p.add_argument("--log-interval", type=_non_negative_number, default=60,
                         help="seconds between fetch_progress.log lines (default: %(default)s)")
    fetch_p.add_argument("--time-limit", type=_duration, metavar="DURATION",
                         help="stop cleanly after this long, as Ctrl-C does (e.g. 23h30m, "
                              "90m, 45s); run again to continue")
    fetch_p.add_argument("--mode", choices=["now", "batch"],
                         help="download now, here (default), or write and submit a batch job "
                              "(needs an install with a batch system)")
    fetch_p.add_argument("--script", metavar="PATH",
                         help="batch: where to write the job script "
                              "(default: <input dir>/batch/emu_fetch_<date>.pbs)")
    fetch_p.add_argument("--pbs-directive", action="append", metavar="LINE",
                         help="batch: a #PBS line of your own, e.g. '-W group_list=g12345' "
                              "(repeatable)")
    fetch_p.add_argument("--save-settings", action="store_true",
                         help="batch: keep the --pbs-directive lines in ~/.emu/settings.json")
    fetch_p.add_argument("--walltime", metavar="HH:MM:SS",
                         help="batch: the job's walltime (default: the site's)")
    submit_g = fetch_p.add_mutually_exclusive_group()
    submit_g.add_argument("--submit", dest="submit", action="store_true", default=None,
                          help="batch: submit the job with qsub")
    submit_g.add_argument("--no-submit", dest="submit", action="store_false",
                          help="batch: only write the job script")
    fetch_p.add_argument("--no-space-check", action="store_true",
                         help="start even if the space or quota check finds too little room")
    fetch_p.add_argument("--verify-only", action="store_true",
                         help="only re-check md5s of files already on disk; no download, "
                              "no network access, no credentials")
    fetch_p.add_argument("--no-postprocess", action="store_true",
                         help="skip building state_weekly_rev_time_227808 after a trc fetch")
    fetch_p.add_argument("--user", help=f"Earthdata username (else ${ENV_USER}, else prompt)")
    fetch_p.add_argument("--password",
                         help=f"ECCO Drive WebDAV password (else ${ENV_PASSWORD}, else prompt)")

    # `emu inputs status`
    status_p = inputs_sub.add_parser(
        "status", help="show download progress for a directory (changes nothing)")
    status_p.add_argument("--dir", help="EMU input directory (default for an install: "
                                        "<inputs root>/<release>)")
    status_p.add_argument("--tools", type=_tool_list, metavar="TOOL[,TOOL...]",
                          help="count only these tools' files (default: all files)")
    status_p.add_argument("--release", default="v4r4-llc90-flux",
                          help="ECCO release (default: %(default)s)")

    # `emu setup`
    setup_p = subparsers.add_parser(
        "setup", help="install EMU for every user of this system, or update an install",
        description="Install EMU from this ECCO-EIS checkout into a directory every user "
                    "can run it from, or update an existing install.")
    setup_p.add_argument("--source", default=str(REPO_ROOT),
                         help="ECCO-EIS git checkout to install (default: %(default)s)")
    setup_p.add_argument("--prefix", help="install directory (an existing install is updated)")
    setup_p.add_argument("--inputs-root",
                         help="directory for input files; each release gets a subdirectory")
    setup_p.add_argument("--python", help="python3 (3.9+) for the install "
                                          "(default: the one running this)")
    setup_p.add_argument("--batch", choices=["pbs", "none"], help="batch system (default: none)")
    setup_p.add_argument("--pbs-directive", action="append", metavar="LINE",
                         help="a #PBS line for every user's jobs, e.g. '-q long' (repeatable)")
    setup_p.add_argument("--walltime", metavar="HH:MM:SS", help="default batch job walltime")
    setup_p.add_argument("--front-end", metavar="HOST",
                         help="host batch jobs reach the internet through, e.g. pfe "
                              "('none' to remove)")
    setup_p.add_argument("--runner", choices=["singularity"],
                         help="how EMU's programs are run (default with images: singularity)")
    setup_p.add_argument("--mitgcm-image", metavar="SIF",
                         help="Singularity image with the MITgcm executables "
                              "('none' to remove)")
    setup_p.add_argument("--tools-image", metavar="SIF",
                         help="Singularity image with EMU's tool programs ('none' to remove)")
    setup_p.add_argument("--allow-dirty", action="store_true",
                         help="install the last commit even if the checkout has uncommitted "
                              "changes")
    setup_p.add_argument("--yes", action="store_true", help="ask no questions")

    # `emu run TOOL`
    run_p = subparsers.add_parser(
        "run", help="run an EMU tool in the current directory (as emu.sh does)",
        description="Run an EMU tool in the current directory, asking the tool's own "
                    "questions (or replaying them from an answers file). The answers are "
                    "saved in the run directory's temp/emu_answers.txt.")
    run_p.add_argument("tool", choices=sorted(RUN_TOOLS), help="the tool to run")
    run_p.add_argument("--answers", metavar="FILE",
                       help="replay the answers in FILE (e.g. a run's emu_answers.txt) "
                            "instead of asking")
    run_p.add_argument("--input-dir", metavar="DIR",
                       help="EMU input directory, used as given but made absolute "
                            "(default: the install's <inputs root>/<release>)")
    run_p.add_argument("--scheduler", choices=["direct", "pbs"], default="direct",
                       help="run the calculation now, here (direct, the default), or as a "
                            "PBS job (for tools that have one; samp runs here, as in 1.2a)")
    run_p.add_argument("--walltime", metavar="HH:MM:SS",
                       help="pbs: the job's walltime (default: yours, else the site's)")
    run_p.add_argument("--no-submit", action="store_true",
                       help="pbs: only write the job script (in the run's temp/)")
    run_p.add_argument("--pbs-directive", action="append", metavar="LINE",
                       help="pbs: a #PBS line of your own, e.g. '-W group_list=g12345' "
                            "(repeatable; asked for at a terminal when not given)")
    run_p.add_argument("--save-settings", action="store_true",
                       help="pbs: keep the --pbs-directive lines in ~/.emu/settings.json")

    parser._inputs_parser = inputs
    return parser


CRED_FILE = ".emu_cred"


def cred_file_path():
    """~/.emu_cred: the user's own credentials file."""
    return os.path.join(os.path.expanduser("~"), CRED_FILE)


def read_cred_file(path):
    """{name: value} for the two EMU credentials in path, which holds
    tcsh `setenv NAME value` or sh `export NAME=value` lines (comments
    and blank lines allowed). None if the file doesn't exist. The file
    must be readable only by its owner (mode 600).
    """
    if not os.path.exists(path):
        return None
    if os.stat(path).st_mode & 0o077:
        raise CredentialsError(f"{path} is readable by others; it holds your password, so "
                               f"emu won't use it until you run: chmod 600 {path}")
    found = {}
    try:
        f = open(path)
    except OSError as error:
        raise CredentialsError(f"Can't read {path}: {error.strerror}") from None
    with f:
        for number, line in enumerate(f, 1):
            text = line.strip()
            if not text or text.startswith("#"):
                continue
            # setenv NAME value   or   export NAME=value
            try:
                words = shlex.split(text)
            except ValueError:
                words = []
            if len(words) == 3 and words[0] == "setenv":
                name, value = words[1], words[2]
            elif len(words) == 2 and words[0] == "export" and "=" in words[1]:
                name, value = words[1].split("=", 1)
            else:
                raise CredentialsError(
                    f"{path}, line {number}: expected `setenv NAME value` or "
                    f"`export NAME=value`")
            if name in (ENV_USER, ENV_PASSWORD):
                found[name] = value
    return found


def get_credentials(args):
    """Return (username, password): from --user/--password, else the
    EMU_EARTHDATA_USER/EMU_WEBDAV_PASSWORD environment variables, else
    ~/.emu_cred, else an interactive prompt. The WebDAV password is
    shown as it is typed so the user can check it; it is a
    download-only password.
    """
    user = args.user or os.environ.get(ENV_USER)
    password = args.password or os.environ.get(ENV_PASSWORD)

    # ~/.emu_cred fills in whatever the options and environment didn't give
    if not user or not password:
        path = cred_file_path()
        from_file = read_cred_file(path)
        if from_file:
            used = (not user and ENV_USER in from_file) or \
                   (not password and ENV_PASSWORD in from_file)
            user = user or from_file.get(ENV_USER)
            password = password or from_file.get(ENV_PASSWORD)
            if used:
                print(f"Using credentials from {path}.")

    # With no terminal (nohup, batch job, stdin from a file) nobody can
    # answer a prompt, so say what to set instead of waiting or crashing
    if (not user or not password) and not _can_prompt():
        needed, lines = [], []
        if not user:
            needed.append(f"the Earthdata username (--user or ${ENV_USER})")
            lines.append(f"`setenv {ENV_USER} ...`")
        if not password:
            needed.append(f"the ECCO Drive WebDAV password (--password or ${ENV_PASSWORD})")
            lines.append(f"`setenv {ENV_PASSWORD} ...`")
        raise CredentialsError(
            "No terminal to prompt for credentials; please give " + " and ".join(needed)
            + f", or put {' and '.join(lines)} in ~/{CRED_FILE} (mode 600).")
    # Ask for what is still missing; note that it was typed, so guided
    # mode can offer to save it
    args.typed_credentials = not user or not password
    try:
        if not user:
            user = input("Earthdata username: ").strip()
        if not password:
            password = input("ECCO Drive WebDAV password (not your Earthdata password): ").strip()
    except EOFError:
        raise CredentialsError("No credentials entered (end of input).")
    return user, password


def save_cred_file(path, auth):
    """Write a new ~/.emu_cred (mode 600) holding auth as tcsh setenv
    lines, the format read_cred_file reads. Never replaces a file.
    """
    text = ("# ECCO Drive credentials for EMU (Earthdata username, WebDAV password)\n"
            f"setenv {ENV_USER} {shlex.quote(auth[0])}\n"
            f"setenv {ENV_PASSWORD} {shlex.quote(auth[1])}\n")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)
    os.chmod(path, 0o600)


def offer_to_save_credentials(auth):
    """Guided mode, after typed credentials passed the check: offer once
    to save them in ~/.emu_cred if there is no such file yet.
    """
    path = cred_file_path()
    if os.path.exists(path):
        return
    answer = input(f"Save these credentials in {path} (readable only by you) so you aren't "
                   "asked again? [Y/n] > ").strip().lower()
    if answer not in ("", "y", "yes"):
        return
    try:
        save_cred_file(path, auth)
    except OSError as error:
        print(f"emu: could not write {path}: {error.strerror}; continuing without it.")
        return
    print(f"Saved in {path}. Later downloads and batch jobs use it without asking.")

TOOL_MENU = [
    ("samp", "Sampling"),
    ("fgrd", "Forward Gradient"),
    ("adj", "Adjoint"),
    ("conv", "Convolution"),
    ("trc", "Tracer"),
    ("budg", "Budget"),
    ("msim", "Modified Simulation"),
    ("atrb", "Attribution"),
]


def ask_directory(default):
    """Ask for the input directory until the answer is usable."""
    while True:
        answer = input(f"Directory for EMU input files (emu_input_dir)?\n"
                       f"  [default: {default}] > ").strip()
        path = os.path.abspath(os.path.expanduser(answer or default))
        if os.path.exists(path) and not os.path.isdir(path):
            print(f"  {path} exists and is not a directory.")
            continue
        return path


def ask_tools(entries, release):
    """Show each tool's extra download size and ask which to fetch.

    Returns (tools, select_all): a list of tool names in menu order, or
    (None, True) for all tools.
    """
    menu = [(name, label) for name, label in TOOL_MENU if name in release.tool_groups]
    always = select_entries(entries, release, tools=[])
    always_paths = {e.path for e in always}

    # Each tool's size beyond the always-downloaded files
    extra = {}
    for name, _ in menu:
        files = select_entries(entries, release, tools=[name])
        extra[name] = sum(e.size for e in files if e.path not in always_paths)
    total = sum(e.size for e in entries)

    print(f"Which EMU tools will you use? Files each needs "
          f"(always included: {sum(e.size for e in always) / 1e9:.1f} GB):")
    for number, (name, label) in enumerate(menu, start=1):
        print(f"  {number}) {name:<5} {label:<20} +{extra[name] / 1e9:,.1f} GB")
    print(f"  0) all tools{'':<16} {total / 1e9:,.1f} GB")

    while True:
        answer = input("Enter numbers separated by commas (e.g. 1,6) > ").strip()
        try:
            numbers = {int(part) for part in answer.split(",") if part.strip()}
        except ValueError:
            numbers = set()
        if numbers == {0}:
            return None, True
        if numbers and all(1 <= n <= len(menu) for n in numbers):
            return [menu[n - 1][0] for n in sorted(numbers)], False
        print(f"  Please enter one or more of 1-{len(menu)}, or 0 for all tools.")


def built_command(args):
    """The non-interactive command equivalent to the answers given."""
    return shlex.join(["emu"] + built_args(args))


def built_args(args):
    """The arguments (after `emu`) of that command, as a list."""
    parts = ["inputs", "fetch", "--dir", args.dir]
    parts += ["--all"] if args.all else ["--tools", ",".join(args.tools)]
    defaults = build_parser(guided=True).parse_args(["inputs", "fetch"])
    for option in ["release", "jobs", "tries", "log_interval"]:
        if getattr(args, option) != getattr(defaults, option):
            parts += [f"--{option.replace('_', '-')}", str(getattr(args, option))]
    if args.time_limit:
        parts += ["--time-limit", args.time_limit]
    if args.verify_only:
        parts.append("--verify-only")
    if args.no_postprocess:
        parts.append("--no-postprocess")
    return parts


def status_command(args, root):
    """The `emu inputs status` command for this fetch's directory and selection."""
    parts = ["emu", "inputs", "status", "--dir", root]
    if not args.all:
        parts += ["--tools", ",".join(args.tools)]
    if args.release != build_parser(guided=True).parse_args(["inputs", "fetch"]).release:
        parts += ["--release", args.release]
    return shlex.join(parts)


def ask_where_to_run(args, selected, root, batch=False):
    """Guided mode: say how long the download may take and ask where to
    run it. Return "session" (a screen/tmux session), "here" (this
    terminal), "batch" (a batch job; offered only if `batch`) or None
    (don't start).
    """
    # Bytes still to fetch: the selection minus files already recorded
    remaining = sum(e.size for e in remaining_files(selected, root))
    seconds = session.estimate_seconds(remaining)
    inside = session.current_session()
    kind = session.available_kind()
    print(f"Still to download: {remaining / 1e9:,.1f} GB, "
          f"{session.format_duration(seconds)} at {session.ESTIMATE_RATE / 1e6:.0f} MB/s.")

    # Already in a screen/tmux session, or a short download: just confirm
    if not batch and (inside or seconds < session.LONG_DOWNLOAD_SECONDS or kind is None):
        if inside:
            print(f"You are in a {inside} session: you can leave it running with "
                  f"{session.KINDS[inside]['detach']} and log off.")
        elif seconds >= session.LONG_DOWNLOAD_SECONDS:
            # Long, and no screen/tmux here: point to nohup instead
            log = os.path.join(root, "fetch.out")
            print("In this terminal it stops if you log off or lose the connection, and "
                  "neither screen nor tmux is installed here. To run it unattended, set "
                  f"${ENV_USER} and ${ENV_PASSWORD}, then run\n"
                  f"  nohup {built_command(args)} > {shlex.quote(log)} 2>&1 &")
        answer = input("Start downloading now? [Y/n] > ").strip().lower()
        return "here" if answer in ("", "y", "yes") else None

    # Choices: a screen session (if there's a program for it and we're not
    # in one), here, a batch job (if the site has one), or not now
    choices = []
    if kind and not inside:
        choices.append(("session", f"Start it in a {kind} session (recommended): you can log "
                                   "off and come back"))
    choices.append(("here", "Start it here, in this terminal"
                    + (f" (you are in a {inside} session)" if inside else "")))
    if batch:
        choices.append(("batch", "Run it as a batch job (written for you; you can submit it "
                                 "now or later)"))
    print("In this terminal it stops if you log off or lose the connection."
          if not inside else "Where should it run?")
    for number, (_, text) in enumerate(choices, 1):
        print(f"  {number}) {text}")
    print("  0) Don't start now")
    while True:
        answer = input("Choice [1] > ").strip() or "1"
        if answer == "0":
            return None
        if answer.isdigit() and 1 <= int(answer) <= len(choices):
            return choices[int(answer) - 1][0]
        print(f"  Please enter 1-{len(choices)} or 0.")


def run_as_batch(args, release, root, site, guided):
    """Write the batch job for this fetch and submit it (or say how).
    The job reads ~/.emu_cred, so in guided mode a missing file is
    offered first: the credentials are asked, checked and saved.
    """
    # The job's credentials: ~/.emu_cred (offer to create it, guided)
    path = cred_file_path()
    cred_ok = os.path.exists(path)
    try:
        if cred_ok:
            read_cred_file(path)  # refuses a file others can read
        elif guided:
            print(f"The job reads your credentials from {path}, which doesn't exist yet.")
            auth = get_credentials(args)
            _, problem = connect(release, auth)
            if problem:
                print(f"emu: {problem}", file=sys.stderr)
                return EXIT_USAGE
            offer_to_save_credentials(auth)
            cred_ok = os.path.exists(path)
    except CredentialsError as error:
        print(f"emu: {error}", file=sys.stderr)
        return EXIT_USAGE

    # Write the script; submit it now, or say how
    try:
        if args.time_limit:
            print(f"Note: --time-limit is set from the walltime in a batch job "
                  f"(--time-limit {args.time_limit} is not used).")
        # The job's fetch: every option given here, with the absolute
        # directory and the release named, but its own --time-limit
        args.dir = root
        fetch_args = built_args(args)
        if "--time-limit" in fetch_args:
            i = fetch_args.index("--time-limit")
            del fetch_args[i:i + 2]
        if "--release" not in fetch_args:
            fetch_args += ["--release", release.name]
        script, now = prepare_job(args, fetch_args, root, site, guided, cred_ok=cred_ok)
        if not now:
            if cred_ok:
                print(f"\nNot submitted. To submit it:\n  qsub {script}")
            return EXIT_OK
        job = submit(script)
    except (SubmitError, SettingsError, ValueError) as error:
        print(f"emu: {error}", file=sys.stderr)
        return EXIT_USAGE
    except OSError as error:
        print(f"emu: {error.filename or 'a file'}: {error.strerror}", file=sys.stderr)
        return EXIT_USAGE
    print(f"\nSubmitted job {job}. The job's output goes to {os.path.dirname(script)}/.")
    print(f"To check progress:  {status_command(args, root)}")
    print(f"If it ends before the download is finished, submit it again:  qsub {script}")
    return EXIT_OK


def run_in_session(args, selected, root, auth):
    """Start the fetch in a new screen/tmux session attached to this
    terminal; after the user detaches (or it ends), say how to come back.
    """
    kind = session.available_kind()
    name = session.free_name(kind)
    host = session.hostname()
    lines = session.instructions(kind, name, host, status_command(args, root))

    # The command the session runs: the install's bin/emu (which sets
    # EMU_HOME and isolates Python), else this same emu, with every answer
    # as an option
    home = os.environ.get("EMU_HOME")
    if home:
        command = [os.path.join(home, "bin", "emu")] + built_args(args)
    else:
        package_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        command = [sys.executable, "-I", "-c",
                   f"import sys; sys.path.insert(0, {package_dir!r}); "
                   "from emu.cli import main; sys.exit(main())"] + built_args(args)
    cred_dir = session.write_credentials(auth, ENV_USER, ENV_PASSWORD)
    try:
        script = session.inner_script(cred_dir, command, kind, lines, built_command(args))
        session.log_start(root, kind, name, host, PROGRESS_LOG)
        print(f"\nStarting the download in {kind} session {name} on {host}.")
        for line in lines:
            print(line)
        detached = session.start(kind, name, script)
    finally:
        # The session deletes the credentials as it starts; make sure
        # they're gone even if it never started
        shutil.rmtree(cred_dir, ignore_errors=True)

    # Back in this terminal: either detached (still running) or ended
    if detached:
        print(f"\nDetached. The download continues in {kind} session {name} on {host}.")
        for line in lines[1:]:
            print(line)
    else:
        print(f"\nThe {kind} session {name} has ended.")
        print(format_status(collect_status(selected, root)))
    return EXIT_OK


def check_credentials(release, auth, opener, raise_cert_errors=False):
    """Request the release's base URL once, as `wget --spider` does in
    1.2a. Return None if the credentials work, else an error message.
    With raise_cert_errors, a failed certificate check is raised (as
    urllib.error.URLError) instead, so another CA list can be tried.
    """
    request = urllib.request.Request(release.base_url.rstrip("/") + "/")
    token = base64.b64encode(f"{auth[0]}:{auth[1]}".encode()).decode()
    request.add_header("Authorization", f"Basic {token}")
    try:
        with opener.open(request, timeout=30):
            return None
    except urllib.error.HTTPError as error:
        error.close()
        if error.code in (401, 403):
            return (f"ECCO Drive rejected the credentials (HTTP {error.code}). Check your "
                    "Earthdata username and your ECCO Drive WebDAV password (not your "
                    "Earthdata password; see https://ecco.jpl.nasa.gov/drive/).")
        return f"Credential check got HTTP {error.code} from {release.base_url}"
    except (urllib.error.URLError, OSError) as error:
        if raise_cert_errors and is_cert_error(error):
            raise
        return f"Cannot reach {release.base_url}: {error}"


def connect(release, auth, ca_files=None):
    """Check the credentials with an opener whose CA list verifies ECCO
    Drive's certificate: urllib's default first, then the system CA
    lists (see emu.inputs.tls). Return (opener, None) on success, else
    (None, error message).
    """
    tried = []
    for ca_file, opener in candidate_openers(ca_files):
        # Check the credentials (and the certificate) with this CA list
        try:
            problem = check_credentials(release, auth, opener, raise_cert_errors=True)
        except urllib.error.URLError:
            if ca_file is not None:
                tried.append(ca_file)
            continue
        if problem is None and ca_file is not None:
            print(f"Python's own CA list could not verify {release.base_url}; "
                  f"using the system CA list {ca_file}.")
        return (opener, None) if problem is None else (None, problem)
    # No CA list verified the certificate
    return None, cert_help(release.base_url, tried)


def site_input_dir(release_name):
    """The install's default input directory for a release, or None in
    a development checkout. SettingsError if site.json is bad.
    """
    site = load_site()
    return default_input_dir(release_name, site) if site is not None else None


def remaining_files(selected, root):
    """The selected entries not yet recorded as verified in root."""
    verified = FetchState(os.path.join(root, STATE_FILE)).load_verified()
    return [e for e in selected if (verified.get(e.path) or {}).get("md5") != e.md5]


def check_location(root, selected, space=True):
    """The write check and, if space, the space/quota check for the
    files still to fetch. Return (level, [messages]).
    """
    result = checks.check_writable(root)
    if result.level == checks.PROBLEM:
        # Someone else's (shared) input directory: say who can fetch into it
        owner = checks.owner_name(checks.nearest_existing(root))
        if owner != pwd.getpwuid(os.getuid()).pw_name:
            return checks.PROBLEM, [f"{result.message} Ask {owner} to fetch the missing "
                                    "inputs, or use a directory of your own (--dir)."]
        return checks.PROBLEM, [result.message]
    if not space:
        return checks.OK, []
    todo = remaining_files(selected, root)
    result = checks.check_space(root, sum(e.size for e in todo), len(todo))
    return result.level, [result.message]


def run_status(args):
    """`emu inputs status`: print progress for --dir; returns the exit code."""
    # The directory: --dir, else the install's default for the release
    if args.dir is None:
        try:
            args.dir = site_input_dir(args.release)
        except SettingsError as error:
            print(f"emu: {error}", file=sys.stderr)
            return EXIT_USAGE
        if args.dir is None:
            print("emu: give the input directory with --dir", file=sys.stderr)
            return EXIT_USAGE
    root = os.path.abspath(args.dir)
    if not os.path.isdir(root):
        print(f"emu: {root} does not exist or is not a directory", file=sys.stderr)
        return EXIT_USAGE
    try:
        release = load_release(args.release)
    except ReleaseNotFoundError as error:
        print(f"emu: {error}", file=sys.stderr)
        return EXIT_USAGE
    inventory = Path(release.inventory_path)
    if not inventory.is_absolute():
        inventory = REPO_ROOT / inventory
    entries = parse_inventory(inventory)
    try:
        selected = select_entries(entries, release, tools=args.tools, select_all=not args.tools)
    except UnknownToolError as error:
        print(f"emu: {error}", file=sys.stderr)
        return EXIT_USAGE
    description = (f"tools {', '.join(args.tools)} of release {release.name}" if args.tools
                   else f"all files of release {release.name}")
    print(f"{root}")
    print(format_status(collect_status(selected, root), description))
    return EXIT_OK


def _limit_seconds(args):
    """--time-limit in seconds, or None."""
    return parse_duration(args.time_limit) if args.time_limit else None


def run_verify(args, selected, guided):
    """`emu inputs fetch --verify-only`: re-check md5s of the selected
    files on disk, with no network access and no credentials.
    """
    root = os.path.abspath(args.dir)
    if not os.path.isdir(root):
        print(f"emu: {root} does not exist or is not a directory", file=sys.stderr)
        return EXIT_USAGE
    if guided:
        print(f"\nThis is the same as running:\n  {built_command(args)}\n")
        if input("Start checking now? [Y/n] > ").strip().lower() not in ("", "y", "yes"):
            print("Not started.")
            return EXIT_OK

    total = sum(e.size for e in selected)
    print(f"Checking {len(selected):,} files ({total / 1e9:,.1f} GB) in {root} "
          "against the inventory md5s (no network access)")
    try:
        summary = verify(selected, root, jobs=args.jobs, time_limit=_limit_seconds(args))
    except LockHeldError as error:
        print(f"emu: {error}", file=sys.stderr)
        return EXIT_USAGE

    print(f"{summary.ok:,} correct, {len(summary.missing):,} missing, "
          f"{len(summary.wrong_size):,} wrong size, {len(summary.wrong_md5):,} wrong md5"
          + (f", {len(summary.errors):,} could not be checked" if summary.errors else ""))
    if summary.problems:
        print(f"Problems (also in {os.path.join(root, VERIFY_FAILURES_FILE)}):")
        for label, items in [("missing", summary.missing), ("wrong size", summary.wrong_size),
                             ("wrong md5", summary.wrong_md5)]:
            for e in sorted(items, key=lambda e: e.path)[:20]:
                print(f"  {label}: {e.path}")
            if len(items) > 20:
                print(f"  ... and {len(items) - 20} more {label}")
        for e, message in sorted(summary.errors, key=lambda r: r[0].path):
            print(f"  could not check: {e.path}: {message}")
        print("Run `emu inputs fetch` without --verify-only to download or repair them.")
    if summary.time_limit_reached:
        print(f"Stopped at the time limit ({args.time_limit}); run the same command again "
              "to finish checking.")
    elif summary.interrupted:
        print("Interrupted; run the same command again to finish checking.")
    if summary.exit_code == EXIT_OK:
        print("All files correct.")
    return summary.exit_code


def run_fetch(args):
    """`emu inputs fetch`: returns the exit code."""
    # Release and file selection come first, so usage errors cost nothing
    try:
        release = load_release(args.release)
    except ReleaseNotFoundError as error:
        print(f"emu: {error}", file=sys.stderr)
        return EXIT_USAGE
    inventory = Path(release.inventory_path)
    if not inventory.is_absolute():
        inventory = REPO_ROOT / inventory
    entries = parse_inventory(inventory)

    # The install's default directory for this release (None in a checkout)
    try:
        default_dir = site_input_dir(release.name)
    except SettingsError as error:
        print(f"emu: {error}", file=sys.stderr)
        return EXIT_USAGE

    # Guided mode: ask for whatever wasn't given on the command line (the
    # directory last, so its checks know what is to be fetched)
    guided = _interactive() and (args.dir is None or not (args.tools or args.all))
    if args.dir is None and not guided:
        if default_dir is None:
            print("emu: give the input directory with --dir", file=sys.stderr)
            return EXIT_USAGE
        args.dir = default_dir
    asked_dir = guided and args.dir is None
    if guided:
        print(f"\nEMU input download (release {release.name})\n")
        if args.dir is None:
            args.dir = ask_directory(default_dir or os.path.join(os.getcwd(), "emu_input_dir"))
            print()
        if not (args.tools or args.all):
            args.tools, args.all = ask_tools(entries, release)
            print()

    try:
        selected = select_entries(entries, release, tools=args.tools, select_all=args.all)
    except UnknownToolError as error:
        print(f"emu: {error}", file=sys.stderr)
        return EXIT_USAGE

    # Write and space checks now that the selection is known; a directory
    # chosen in guided mode can be replaced, a given one stops the run
    space = not (args.verify_only or args.no_space_check)
    while True:
        level, messages = check_location(os.path.abspath(args.dir), selected, space=space)
        if level != checks.PROBLEM:
            for message in messages if level == checks.WARNING else []:
                print(f"Note: {message}")
            break
        if not asked_dir:
            for message in messages:
                print(f"emu: {message}", file=sys.stderr)
            if space and "Can't write" not in messages[0]:
                print("emu: use --no-space-check to start anyway", file=sys.stderr)
            return EXIT_USAGE
        for message in messages:
            print(f"  {message}")
        if "Can't write" in messages[0] or "not a directory" in messages[0]:
            print("  Choose another directory.")
        else:
            choice = None
            while choice not in ("", "1", "2"):
                choice = input("  1) Enter another directory  2) Keep this one [1] > ").strip()
            if choice == "2":
                break
        args.dir = ask_directory(args.dir)
        print()

    if guided:
        names = "all tools" if args.all else ", ".join(args.tools)
        print(f"Selected: {names} — {len(selected):,} files, "
              f"{sum(e.size for e in selected) / 1e9:,.1f} GB")

    if args.verify_only:
        return run_verify(args, selected, guided)

    # A batch job needs an install whose site has a batch system
    root = os.path.abspath(args.dir)
    site = load_site()
    has_batch = site is not None and site.batch_system == "pbs"
    if args.mode == "batch" and not has_batch:
        print("emu: --mode batch needs an EMU install whose site settings have a batch "
              "system (`emu setup --batch pbs`)", file=sys.stderr)
        return EXIT_USAGE
    where = "batch" if args.mode == "batch" else "here"
    if guided and args.mode is None:
        print(f"\nThis is the same as running:\n  {built_command(args)}\n"
              "(Use that command to rerun.)\n")
        where = ask_where_to_run(args, selected, root, batch=has_batch)
        if where is None:
            print("Not started.")
            return EXIT_OK
    if where == "batch":
        return run_as_batch(args, release, root, site, guided)

    try:
        auth = get_credentials(args)
    except CredentialsError as error:
        print(f"\nemu: {error}", file=sys.stderr)
        return EXIT_USAGE
    opener, problem = connect(release, auth)
    if problem:
        print(f"emu: {problem}", file=sys.stderr)
        return EXIT_USAGE
    if guided and getattr(args, "typed_credentials", False):
        offer_to_save_credentials(auth)
    if where == "session":
        return run_in_session(args, selected, root, auth)
    if guided:
        print(f"To check progress from another terminal:  {status_command(args, root)}")
    print(f"Fetching {len(selected):,} files ({sum(e.size for e in selected) / 1e9:.1f} GB) "
          f"of release {release.name} into {root}")
    try:
        summary = fetch(
            selected, lambda path: to_url(path, release), root, auth,
            jobs=args.jobs, tries=args.tries, opener=opener, log_interval=args.log_interval,
            time_limit=_limit_seconds(args),
        )
    except LockHeldError as error:
        print(f"emu: {error}", file=sys.stderr)
        return EXIT_USAGE

    # Final report
    print(f"{summary.downloaded} downloaded, "
          f"{summary.skipped + summary.verified_existing} already in place, "
          f"{len(summary.failed)} failed")
    if summary.failed:
        print(f"Failed files (also in {os.path.join(root, FAILURES_FILE)}):")
        for result in sorted(summary.failed, key=lambda r: r.path):
            print(f"  {result.path}: {result.error}")
    if summary.time_limit_reached:
        print(f"Stopped at the time limit ({args.time_limit}); {summary.not_attempted} files "
              "not attempted. Run the same command again to continue.")
    elif summary.interrupted:
        print(f"Interrupted; {summary.not_attempted} files not attempted. "
              "Run the same command again to continue.")
    if summary.exit_code == EXIT_OK:
        print("All files in place.")

    # The release's post-fetch step (V4r4: build state_weekly_rev_time_227808
    # for the Tracer Tool), only after a clean fetch and unless switched off
    exit_code = summary.exit_code
    rule = release.postprocess
    wanted = rule and (args.all or rule["tool"] in (args.tools or []))
    if wanted and args.no_postprocess:
        print(f"Skipping {rule['script']} (--no-postprocess).")
    elif wanted and exit_code == EXIT_OK:
        print(f"Running {rule['script']} to build {rule['creates']} ...")
        result = postprocess(release, selected, root, tools=args.tools, select_all=args.all)
        log = os.path.join(root, POSTPROCESS_LOG)
        if result.status == POSTPROCESS_FAILED:
            print(f"emu: post-processing failed: {result.message} (see {log})")
            exit_code = EXIT_FAILURES
        else:
            print(f"Post-processing: {result.status}"
                  + (f" ({result.message})" if result.message else ""))
    return exit_code


class RunRefused(Exception):
    """`emu run` can't start (no install, settings, directory, lock); says why."""


def run_settings(args):
    """The install's settings for `emu run`: (site, runner, tools image,
    input dir). RunRefused when there is no install, or it has no
    runner or tools image. The input dir is --input-dir (made absolute,
    links not resolved), else <inputs_root>/<release>.
    """
    # An install (EMU_HOME) with its site settings
    try:
        site = load_site()
    except SettingsError as error:
        raise RunRefused(str(error))
    if site is None:
        raise RunRefused("running EMU's tools needs an EMU install (made with `emu setup`; "
                         "EMU_HOME is not set): this emu is a development checkout")
    # The runner and the tools image, from `emu setup`
    if site.runner is None:
        raise RunRefused(f"this install has no runner for EMU's programs ({site.path} has "
                         "none); set it and the images with `emu setup --runner singularity "
                         "--tools-image SIF --mitgcm-image SIF`")
    if site.tools_image is None:
        raise RunRefused(f"this install has no tools image ({site.path} has no images.tools); "
                         "set it with `emu setup --tools-image SIF`")
    # The input directory string, as given (links not resolved, so an
    # absolute path gives samp.info as 1.2a's), but made absolute: job
    # steps run in <run dir>/temp, where a relative path would bind the
    # wrong directory
    input_dir = os.path.abspath(args.input_dir or default_input_dir(RUN_RELEASE, site))
    try:
        runner = SingularityRunner.from_install(input_dir)
    except RunnerError as error:
        raise RunRefused(str(error))
    return site, runner, site.tools_image, input_dir


def _same_or_under(path, top):
    """Whether path (resolved) is top (resolved) or inside it."""
    path, top = os.path.realpath(path), os.path.realpath(top)
    return path == top or path.startswith(top.rstrip(os.sep) + os.sep)


def refused_directory(cwd, prefix, input_dir, images):
    """Why `emu run` may not run in cwd (as emu.sh refuses EMU's own
    directories), or None: the install prefix or anything under it, the
    input directory, or a directory holding the images.
    """
    # The install (programs and user interface) and everything in it
    if _same_or_under(cwd, prefix):
        return f"{cwd} is EMU's install directory {prefix} (or inside it)"
    # The input files
    if os.path.realpath(cwd) == os.path.realpath(input_dir):
        return f"{cwd} is the input directory {input_dir}"
    # Where the images are
    for image in images:
        folder = os.path.dirname(image)
        if os.path.realpath(cwd) == os.path.realpath(folder):
            return f"{cwd} is the images' directory {folder}"
    return None


def make_scheduler(args, site, runner, tool, cwd):
    """The scheduler for --scheduler (PBS: walltime, qsub and cwd checked,
    then the user's #PBS lines taken or asked for); RunRefused when the
    options don't fit it, the site has no PBS or a check fails.
    """
    # The PBS-only options need --scheduler pbs
    if args.scheduler != "pbs":
        for given, option in ((args.walltime, "--walltime"), (args.no_submit, "--no-submit"),
                              (args.pbs_directive, "--pbs-directive"),
                              (args.save_settings, "--save-settings")):
            if given:
                raise RunRefused(f"{option} is for batch jobs; use it with --scheduler pbs")
        return DirectScheduler(runner)
    # A PBS job: the site must have PBS
    if site.batch_system != "pbs":
        raise RunRefused("--scheduler pbs needs an EMU install whose site settings have a "
                         "batch system (`emu setup --batch pbs`)")
    try:
        # The walltime, then what can be checked now (qsub, spaces in cwd),
        # before anything is asked
        personal = load_personal()
        scheduler = PbsScheduler(runner, tool, site=site, personal=personal,
                                 walltime=args.walltime, submit=not args.no_submit)
        scheduler.check(cwd)
        # The user's own #PBS lines: --pbs-directive, else asked at a
        # terminal in a guided run (no --answers; as `emu inputs fetch`
        # asks only when its command leaves something out); saved in
        # ~/.emu/settings.json when the user says so
        if args.pbs_directive is None and not args.answers and _interactive():
            extra, save = ask_personal_lines(lambda prompt: input(prompt), print, site,
                                             personal)
        else:
            extra, save = list(args.pbs_directive or []), args.save_settings
        scheduler.personal = keep_personal_lines(extra, save, personal)
        scheduler.directives = extra
        return scheduler
    except (SchedulerError, SettingsError, SubmitError) as error:
        raise RunRefused(str(error))


def take_lock(cwd, text):
    """Create <cwd>/emu.lock holding text, as emu.sh writes it; RunRefused
    with emu.sh's message when it exists (another run here).
    """
    path = os.path.join(cwd, LOCK_FILE)
    # Created only if absent, so two runs can't both take it
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    except FileExistsError:
        # Who holds it: its first line, as emu.sh reads it
        try:
            with open(path) as f:
                holder = f.readline().strip()
        except OSError:
            holder = "(unknown)"
        raise RunRefused("*** CONFLICT ***\n"
                         f"EMU {holder} is already running in this directory.\n"
                         "Wait until it finishes or run EMU in another directory.\n"
                         f"(or delete file {LOCK_FILE} and rerun EMU if previous run was "
                         "aborted.)")
    except OSError as error:
        raise RunRefused(f"Can't create {path}: {error.strerror}")
    # One line, as `echo "<text>" > emu.lock`
    with os.fdopen(fd, "w") as f:
        f.write(text + "\n")
    return path


def run_tool(args):
    """`emu run TOOL`: the checks, then the tool's steps in the current
    directory under emu.lock; the answers saved in the run's temp/ (or
    ./emu_answers.txt.partial). Returns the exit code.
    """
    tool = RUN_TOOLS[args.tool]
    prog = f"emu run {args.tool}"
    cwd = os.getcwd()

    # Everything that can be checked before anything is written
    try:
        site, runner, image, input_dir = run_settings(args)
        images = [p for p in (site.tools_image, site.mitgcm_image) if p]
        problem = refused_directory(cwd, os.environ["EMU_HOME"], input_dir, images)
        if problem:
            raise RunRefused(f"EMU cannot be run from within EMU's directories: {problem}. "
                             "Change directories and try again (e.g. cd ~/).")
        # The answers: replayed from --answers (header checked), else the terminal
        if args.answers:
            answers = Answers.from_file(args.answers, args.tool, __version__, RUN_RELEASE)
        else:
            answers = Answers(args.tool, __version__, RUN_RELEASE)
        # The tools image: its labels say it is one, for this release
        image = check_image(image, "tools", [RUN_RELEASE])
        # A batch job only for tools that have one (samp runs here, as in 1.2a)
        if args.scheduler == "pbs" and not getattr(tool, "BATCH", False):
            raise RunRefused(f"{args.tool} has no batch job; it runs here, as emu.sh runs "
                             "it (leave out --scheduler pbs)")
        # The scheduler, checked before anything runs (PBS: the user's
        # #PBS lines asked for now)
        scheduler = make_scheduler(args, site, runner, args.tool, cwd)
    except (RunRefused, AnswersError, SetupError) as error:
        print(f"{prog}: {error}", file=sys.stderr)
        return EXIT_USAGE
    except (KeyboardInterrupt, EOFError):
        # Ctrl-C (e.g. in the image check) or no answer: nothing was written
        print(f"\n{prog}: stopped; nothing was run.", file=sys.stderr)
        return EXIT_USAGE

    # PUBLICDIR in the tool's texts: the install's EMU directory (README_<tool>)
    ctx = run_steps.Context(answers=answers, runner=runner, image=image, input_dir=input_dir,
                            public_dir=runner.emu_dir, cwd=cwd, temp_dir=None)
    try:
        take_lock(cwd, tool.LOCK_TEXT)
    except RunRefused as error:
        print(f"{prog}: {error}", file=sys.stderr)
        return EXIT_USAGE

    # The run, under the lock; files readable by all, as emu.sh's umask
    old_umask = os.umask(0o022)
    saved = None
    try:
        all_steps = tool.steps()
        run_steps.run_here(all_steps, ctx)
        # All answers are known once the here-steps are done: save them
        saved = answers.save(ctx.temp_dir)
        print(f"The answers are saved in {saved} (rerun with --answers {saved}).")
        scheduler.run(run_steps.job_steps(all_steps, ctx), ctx.temp_dir)
        return EXIT_OK
    except ToolAbort as error:
        print(f"{prog}: {error}", file=sys.stderr)
        return EXIT_TOOL_FAILED
    except (AnswersError, JobFailed) as error:
        print(f"{prog}: {error}", file=sys.stderr)
        return EXIT_TOOL_FAILED
    except (SchedulerError, RunnerError) as error:
        print(f"{prog}: {error}", file=sys.stderr)
        return EXIT_USAGE
    except KeyboardInterrupt:
        print(f"\n{prog}: interrupted", file=sys.stderr)
        return EXIT_TOOL_FAILED
    except OSError as error:
        # A file the run needs can't be written, moved or run (e.g. no
        # singularity on PATH): one line, not a traceback
        name = f"{error.filename}: " if error.filename else ""
        print(f"{prog}: {name}{error.strerror or error}", file=sys.stderr)
        return EXIT_TOOL_FAILED
    finally:
        # The answers given so far, if not saved yet and there are any: the
        # run's temp/ if it exists, else ./emu_answers.txt.partial (none
        # given: nothing written, so an earlier .partial is kept)
        if saved is None and answers.lines:
            temp = ctx.temp_dir if ctx.temp_dir and os.path.isdir(ctx.temp_dir) else None
            try:
                where = answers.save(temp, cwd=cwd)
                print(f"{prog}: the answers given are in {where}", file=sys.stderr)
            except OSError as error:
                print(f"{prog}: could not save the answers: {error.strerror}", file=sys.stderr)
        os.umask(old_umask)
        # The lock goes however the run ended
        try:
            os.remove(os.path.join(cwd, LOCK_FILE))
        except OSError:
            pass


def main(argv=None):
    # Write each printed line out at once, so a run under nohup shows its
    # opening lines in the output file straight away, not only at the end
    try:
        sys.stdout.reconfigure(line_buffering=True)
    except (AttributeError, ValueError):
        pass  # replaced stream (e.g. in tests) that can't be reconfigured
    # Parse args and dispatch to the subcommand
    parser = build_parser(guided=_interactive())
    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help()
        return EXIT_OK
    if args.command == "setup":
        # In a terminal (and without --yes), ask for what the options didn't give
        if not args.yes and _interactive():
            try:
                ask_setup(args)
            except NotConfirmed:
                print("Not installed.")
                return EXIT_OK
            except (SetupError, SettingsError, VersionError) as error:
                print(f"emu setup: {error}", file=sys.stderr)
                return EXIT_USAGE
            except (EOFError, KeyboardInterrupt):
                print("\nemu setup: stopped; nothing was installed.", file=sys.stderr)
                return EXIT_USAGE
        return run_setup(args)
    if args.command == "run":
        return run_tool(args)
    if args.inputs_command == "fetch":
        # umask 022 for the whole command, so everything it creates in a
        # shared input directory (directories, logs, job scripts as well
        # as the inputs) is readable by other users
        old_umask = os.umask(0o022)
        try:
            return run_fetch(args)
        except KeyboardInterrupt:
            print("\nemu: interrupted", file=sys.stderr)
            return EXIT_FAILURES
        except EOFError:
            print("\nemu: no answer (end of input); nothing started", file=sys.stderr)
            return EXIT_USAGE
        finally:
            os.umask(old_umask)
    if args.inputs_command == "status":
        return run_status(args)
    parser._inputs_parser.print_help()
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
