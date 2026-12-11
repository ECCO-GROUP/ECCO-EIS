"""The Singularity runner: runs a bash command list inside one of EMU's
images, with the binds 1.2a's scripts use:

    <prefix>/ECCO-EIS/emu  -> /ecco/emu       (read-only)
    <input dir>            -> /emu_input_dir  (read-only)
    <run dir (cwd)>        -> /inside_out
    <alt dir> (optional)   -> /inside_alt     (read-only)

The commands start in /inside_out. Before each run a line says which
host directories /inside_out and /inside_alt are (the programs print
the container paths they are given). The program's stdout and stderr are
inherited (never piped: gfortran fully buffers its output when it isn't a
terminal, so prompts would come late). Its stdin is either inherited or
a pipe fed one line at a time from an iterable, flushed per line; the
pipe is closed (end of file) when the lines run out, and no more lines
are sent once the program has exited.
"""

import os
import shlex
import subprocess
import sys
import threading

SINGULARITY = "singularity"
TREE = "ECCO-EIS"
# Characters a --bind spec can't hold in a path (its separators)
BIND_UNSAFE = (":", ",")


class RunnerError(Exception):
    """A program can't be run (missing image, no install); says why."""


def check_bindable(what, path):
    """RunnerError (naming what the path is) when path holds a character
    that can't be in a --bind spec.
    """
    if any(c in str(path) for c in BIND_UNSAFE):
        raise RunnerError(f"the {what} {path} has a ':' or ',' in its path, which "
                          "singularity can't bind; use a path without them")


class SingularityRunner:
    """Runs commands in an image with EMU's binds (see the module doc)."""

    def __init__(self, emu_dir, input_dir, singularity=SINGULARITY):
        self.emu_dir = emu_dir
        self.input_dir = input_dir
        self.singularity = singularity

    @classmethod
    def from_install(cls, input_dir, environ=None):
        """The runner of this install: its EMU dir is <EMU_HOME>/ECCO-EIS/emu."""
        # The install's own copy of ECCO-EIS, found from EMU_HOME
        environ = os.environ if environ is None else environ
        home = environ.get("EMU_HOME")
        if not home:
            raise RunnerError("running EMU's programs needs an EMU install (made with "
                              "`emu setup`; EMU_HOME is not set): this emu is a "
                              "development checkout")
        return cls(os.path.join(home, TREE, "emu"), input_dir)

    def path_note(self, cwd, alt=None):
        """The line saying which host directories the run's container
        paths are (/inside_out, and /inside_alt when bound).
        """
        # The run directory, and the source directory if there is one
        note = f"     (In the container, /inside_out is {os.path.abspath(cwd)}"
        if alt is not None:
            note += f" and /inside_alt is {os.path.abspath(alt)}"
        return note + ")"

    def command_line(self, image, commands, cwd, alt=None):
        """The singularity exec argument list running `commands` (bash,
        starting in /inside_out) in `image`, with cwd bound at /inside_out.
        """
        # The image must exist (checked now, not by singularity later)
        if not os.path.isfile(image):
            raise RunnerError(f"the image {image} doesn't exist (see images in the site "
                              "settings, `emu setup`)")
        # A bind spec is src:dest[:opts], several joined by commas, with
        # no escaping: a path holding ':' or ',' would be misread
        named = [("EMU directory", self.emu_dir), ("input directory", self.input_dir),
                 ("run directory", cwd)]
        if alt is not None:
            named.append(("source directory", alt))
        for what, path in named:
            check_bindable(what, path)
        # The binds, as 1.2a's scripts make them
        binds = [f"{self.emu_dir}:/ecco/emu:ro",
                 f"{self.input_dir}:/emu_input_dir:ro",
                 f"{cwd}:/inside_out"]
        if alt is not None:
            binds.append(f"{alt}:/inside_alt:ro")
        # singularity exec, the binds, the image, and the commands for bash
        args = [self.singularity, "exec"]
        for bind in binds:
            args += ["--bind", bind]
        return args + [image, "bash", "-c", "cd /inside_out\n" + commands]

    def command_text(self, image, commands, cwd, alt=None):
        """command_line as one shell-quoted line, for job scripts."""
        return " ".join(shlex.quote(a) for a in self.command_line(image, commands, cwd, alt))

    def run(self, image, commands, cwd, alt=None, stdin=None, on_sent=None, stop=None,
            on_unsent=None):
        """Run `commands` in `image` from cwd and return the exit status.
        stdin None: the program reads this process's stdin. Otherwise an
        iterable of lines fed to its stdin (see the module doc); on_sent,
        if given, is called with each line once it has been written.
        stop, if given, is a threading.Event set once the program has
        ended (so lines waiting for the terminal can give up), and
        on_unsent is called with a line taken from stdin but not sent
        because the program had ended (so it can be given to the next
        reader instead).
        """
        args = self.command_line(image, commands, cwd, alt)
        # Which host directories the container paths are, shown first
        sys.stdout.write(self.path_note(cwd, alt) + "\n")
        sys.stdout.flush()
        # Inherited stdout/stderr; stdin a pipe only when lines are given
        proc = subprocess.Popen(args, cwd=cwd,
                                stdin=None if stdin is None else subprocess.PIPE)
        pump = None
        try:
            # Feed the lines from a thread, so the program's exit is seen
            # while the pump waits for the next line
            if stdin is not None:
                pump = threading.Thread(target=_pump, args=(proc, stdin, on_sent, on_unsent),
                                        daemon=True)
                pump.start()
            status = proc.wait()
        finally:
            # On an error or Ctrl-C, don't leave the program running
            if proc.poll() is None:
                proc.terminate()
                proc.wait()
            # The program has ended: tell the lines' source, then let the
            # pump finish. With a stop event the pump ends promptly; without
            # one it may be blocked waiting for a line, so don't wait long
            if stop is not None:
                stop.set()
            if pump is not None:
                pump.join(timeout=10 if stop is not None else 1)
        return status


def _pump(proc, lines, on_sent, on_unsent=None):
    """Write lines to proc's stdin one at a time, flushing each; close
    it when they run out; stop once proc has exited.
    """
    pipe = proc.stdin
    try:
        for line in lines:
            # The program has exited: this line and any after aren't
            # sent; this one is handed back (on_unsent)
            if proc.poll() is not None:
                if on_unsent is not None:
                    on_unsent(line)
                break
            # Write and flush one line, so the program gets it now
            text = line if line.endswith("\n") else line + "\n"
            try:
                pipe.write(text.encode())
                pipe.flush()
            except (BrokenPipeError, OSError, ValueError):
                # The program has gone: this line wasn't given to it
                if on_unsent is not None:
                    on_unsent(line)
                break
            # Tell the caller (the answers record) it was sent
            if on_sent is not None:
                on_sent(line.rstrip("\n"))
    finally:
        # End of the lines (or of the program): end of file for it
        try:
            pipe.close()
        except (BrokenPipeError, OSError):
            pass
