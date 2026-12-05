"""Running a long download in a screen (or tmux) session.

A download in a plain terminal stops when the user logs off or the
connection drops. Guided `emu inputs fetch` therefore offers to start it
in a detachable terminal session: the user watches the live progress
line, presses Ctrl-A d (tmux: Ctrl-B d) to leave it running, logs off,
and later reattaches on the same host to see how it ended.

The credentials reach the session through a temporary file readable only
by the user, which the session reads and deletes as it starts. (The
environment can't be used: a tmux server that is already running gives
new sessions its own environment, not the caller's.)
"""

import os
import shlex
import shutil
import socket
import subprocess
import tempfile
import time

# Rough download rate for the time estimate (both full downloads so far
# averaged 80-110 MB/s), and the estimated time above which guided mode
# recommends a session
ESTIMATE_RATE = 80e6
LONG_DOWNLOAD_SECONDS = 30 * 60

BASE_NAME = "emu_fetch"

# How each kind of session is started, reattached and detached from
KINDS = {
    "screen": {"attach": "screen -r {name}", "detach": "Ctrl-A, then d"},
    "tmux": {"attach": "tmux attach -t {name}", "detach": "Ctrl-B, then d"},
}


def current_session(environ=None):
    """'screen' or 'tmux' if we are already inside one, else None."""
    environ = os.environ if environ is None else environ
    if environ.get("STY"):
        return "screen"
    if environ.get("TMUX"):
        return "tmux"
    return None


def available_kind(which=shutil.which):
    """The session program to use: screen if installed, else tmux, else None."""
    for kind in ("screen", "tmux"):
        if which(kind):
            return kind
    return None


def estimate_seconds(remaining_bytes):
    """Rough download time for remaining_bytes, at ESTIMATE_RATE."""
    return remaining_bytes / ESTIMATE_RATE


def format_duration(seconds):
    """Seconds as 'about 3 h 54 min' / 'about 12 min' (at least 1 min)."""
    minutes = max(1, round(seconds / 60))
    if minutes < 60:
        return f"about {minutes} min"
    return f"about {minutes // 60} h {minutes % 60:02d} min"


def session_exists(kind, name, run=subprocess.run):
    """Whether a session called name is running on this host."""
    if kind == "screen":
        # `screen -ls NAME` lists matching sessions as "<pid>.NAME<tab>..."
        result = run(["screen", "-ls", name], capture_output=True, text=True)
        return any(line.split("\t")[1].split(".", 1)[-1] == name
                   for line in result.stdout.splitlines()
                   if line.startswith("\t") and "\t" in line[1:])
    result = run(["tmux", "has-session", "-t", f"={name}"], capture_output=True, text=True)
    return result.returncode == 0


def free_name(kind, run=subprocess.run):
    """emu_fetch, or emu_fetch_2, _3, ... if that name is already in use."""
    name, n = BASE_NAME, 1
    while session_exists(kind, name, run=run):
        n += 1
        name = f"{BASE_NAME}_{n}"
    return name


def instructions(kind, name, host, status_command):
    """The lines telling the user how to leave, come back and check."""
    attach = KINDS[kind]["attach"].format(name=name)
    return [
        f"To leave it running and log off:  press {KINDS[kind]['detach']}",
        f"To come back later:               log in to {host}, then  {attach}",
        f"To check progress from anywhere:  {status_command}",
    ]


def inner_script(cred_dir, command, kind, lines, rerun_command):
    """The shell script the session runs: read and delete the credentials,
    show the instructions, run the download, report how it ended, and
    wait for Enter before closing so the result stays visible.
    """
    quoted = " ".join(shlex.quote(part) for part in command)
    echo = "\n".join(f"echo {shlex.quote(line)}" for line in lines)
    return f"""d={shlex.quote(cred_dir)}
. "$d/credentials"; rm -rf "$d"
echo
{echo}
echo
{quoted}
status=$?
echo
if [ $status -eq 0 ]; then
    echo "Download finished."
else
    echo "Download not finished (exit status $status). To continue, run again:"
    echo {shlex.quote("  " + rerun_command)}
fi
printf 'Press Enter to close this {kind} session. '
read answer
exit $status
"""


def write_credentials(auth, user_var, password_var):
    """Write the credentials as shell exports to a new private temporary
    directory; return the directory (the session deletes it).
    """
    cred_dir = tempfile.mkdtemp(prefix="emu_fetch_")  # mode 700
    path = os.path.join(cred_dir, "credentials")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(f"export {user_var}={shlex.quote(auth[0])}\n"
                f"export {password_var}={shlex.quote(auth[1])}\n")
    return cred_dir


def log_start(root, kind, name, host, log_file):
    """Note in the progress log where the session runs and how to reattach."""
    os.makedirs(root, exist_ok=True)
    attach = KINDS[kind]["attach"].format(name=name)
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    with open(os.path.join(root, log_file), "a") as f:
        f.write(f"{stamp} started in {kind} session {name} on {host}; "
                f"to reattach: log in to {host}, then {attach}\n")


def start(kind, name, script, run=subprocess.run):
    """Start the session attached to this terminal and wait until the
    user detaches or it ends. Return True if it is still running
    (detached), False if it has ended.
    """
    # Run the script with sh in a new, attached session
    if kind == "screen":
        argv = ["screen", "-S", name, "sh", "-c", script]
    else:
        argv = ["tmux", "new-session", "-s", name, "sh", "-c", script]
    run(argv)
    return session_exists(kind, name, run=run)


def hostname():
    """This host's name, as the user would log in to it."""
    return socket.gethostname()
