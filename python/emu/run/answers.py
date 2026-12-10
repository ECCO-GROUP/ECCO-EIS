"""The answers of `emu run`: every answer a tool gets, from the terminal
or replayed from an answers file, and recorded so the run can be
repeated.

Python prompts (the ones 1.2a's bash scripts ask) go through
Answers.ask; a Fortran program's stdin is fed by Answers.feed through
the runner, from the same terminal or file. Every line actually given is
recorded; the record is written to the run directory once it is known
(`emu_answers.txt`), else to ./emu_answers.txt.partial.

An answers file is UTF-8: the header line

    # emu answers v1 tool=<tool> emu=<version> release=<release>

then one line per answer (an empty line is Enter). A file for another
tool or release is refused; one from another EMU version is used, with a
warning.

Replay: the Python prompts take lines in order; the rest go to the
program's stdin, which is then closed. Answers to bash-style prompts are
whitespace-trimmed (as bash's `read` does); lines for a program are
passed as they are. Unlike 1.2a's `read` (without -r), a backslash is
kept as typed: `my\\ dir` stays `my\\ dir`, not `my dir` (EMU's answers
are numbers, letters and paths, which need no escapes).

At a terminal one thread reads it for the prompts and the programs
alike, so a line typed after a program has ended goes to the next
prompt rather than to a reader left behind.
"""

import os
import queue
import sys
import threading

FORMAT = "v1"
RECORD = "emu_answers.txt"
PARTIAL = RECORD + ".partial"


class AnswersError(Exception):
    """An answer can't be had (end of input, a short or wrong file)."""


def header(tool, emu, release):
    """The header line of an answers file."""
    return f"# emu answers {FORMAT} tool={tool} emu={emu} release={release}"


def _warn(message):
    """The default warning: one line on stderr."""
    print(f"emu: warning: {message}", file=sys.stderr)


def read_answers_file(path, tool, emu, release, warn=_warn):
    """The answers in the file at path (after its header), checked
    against this tool, EMU version and release.
    """
    # The whole file, as lines without their newlines
    try:
        with open(path, encoding="utf-8") as f:
            lines = f.read().splitlines()
    except OSError as error:
        raise AnswersError(f"can't read the answers file {path}: {error.strerror}")

    # The header: format, then key=value fields
    words = lines[0].split() if lines else []
    if words[:3] != ["#", "emu", "answers"] or len(words) < 4:
        raise AnswersError(f"{path} is not an answers file (its first line must be the "
                           f"header '{header(tool, emu, release)}')")
    if words[3] != FORMAT:
        raise AnswersError(f"{path} is an answers file of format {words[3]}; this emu "
                           f"reads {FORMAT}")
    fields = dict(w.split("=", 1) for w in words[4:] if "=" in w)

    # Another tool or release is refused, another EMU version warned about
    if fields.get("tool") != tool:
        raise AnswersError(f"{path} holds answers for tool={fields.get('tool')}, "
                           f"not {tool}")
    if fields.get("release") != release:
        raise AnswersError(f"{path} holds answers for release={fields.get('release')}, "
                           f"not {release}")
    if fields.get("emu") != emu:
        warn(f"{path} was recorded with emu {fields.get('emu')}; this is emu {emu} "
             "(prompts may differ)")
    return lines[1:]


class Answers:
    """The answers of one run: where they come from (a terminal, or the
    lines of a file) and the record of those given.
    """

    def __init__(self, tool, emu, release, terminal=None, out=None, lines=None, source=None):
        self.tool, self.emu, self.release = tool, emu, release
        self.terminal = terminal
        self.out = out
        # Replayed lines still to give (None: read the terminal)
        self._pending = None if lines is None else list(lines)
        self.source = source
        self.lines = []
        # The terminal's single reader (started when first needed): its
        # lines in a queue (None: end of input), lines handed back by a
        # program that ended first, and whether end of input was seen
        self._typed = None
        self._held = []
        self._eof = False

    @classmethod
    def from_file(cls, path, tool, emu, release, out=None, warn=_warn):
        """Answers replayed from the answers file at path."""
        lines = read_answers_file(path, tool, emu, release, warn=warn)
        return cls(tool, emu, release, out=out, lines=lines, source=str(path))

    def _screen(self):
        """Where questions are shown (stdout by default)."""
        return self.out if self.out is not None else sys.stdout

    def _say(self, text):
        """Show one line, at once."""
        screen = self._screen()
        screen.write(text + "\n")
        screen.flush()

    def say(self, text):
        """Show one line of a tool's messages, on the same screen as the
        questions (and in order with them).
        """
        self._say(text)

    def _start_reader(self):
        """Start the one thread that reads the terminal (once), so a line
        typed while no one is asking isn't lost by a reader left behind:
        it waits in the queue for the next prompt or program.
        """
        if self._typed is not None:
            return
        terminal = self.terminal if self.terminal is not None else sys.stdin
        self._typed = queue.Queue()

        def read_all():
            # Each line as typed, without its newline; None at end of input
            try:
                while True:
                    line = terminal.readline()
                    if not line:
                        break
                    self._typed.put(line.rstrip("\n"))
            except (OSError, ValueError):
                pass
            self._typed.put(None)
        threading.Thread(target=read_all, daemon=True).start()

    def _typed_line(self, stop=None):
        """The next typed line (one handed back first); None at end of
        input, or once stop (a threading.Event) is set with no line waiting.
        """
        # A line a program didn't take comes first
        if self._held:
            return self._held.pop(0)
        if self._eof:
            return None
        self._start_reader()
        # Wait for the reader; with stop, look at it now and then
        while True:
            try:
                line = self._typed.get(timeout=None if stop is None else 0.05)
            except queue.Empty:
                if stop.is_set():
                    return None
                continue
            if line is None:
                self._eof = True
            return line

    def _hand_back(self, line):
        """A typed line a program didn't take: the next reader gets it."""
        self._held.insert(0, line)

    def _next_line(self, question):
        """The next raw answer line (without its newline) for `question`."""
        # Replaying: the next line of the file, shown as if typed
        if self._pending is not None:
            if not self._pending:
                raise AnswersError(f"the answers file {self.source} is too short: no "
                                   f"answer for the prompt \"{question}\"")
            line = self._pending.pop(0)
            self._say(line)
            return line
        # At the terminal: one line (the terminal echoes it)
        line = self._typed_line()
        if line is None:
            raise AnswersError(f"end of input at the prompt \"{question}\"")
        return line

    def ask(self, question, check=None):
        """Ask a bash-style question: show it, take a line (trimmed, as
        `read` does) and record it; when check(answer) returns a message,
        show it and ask again. Returns the answer.
        """
        while True:
            # The question, then one answer, recorded
            self._say(question)
            answer = self._next_line(question).strip()
            self.lines.append(answer)
            # A bad answer: the message, and the question again
            problem = check(answer) if check is not None else None
            if problem is None:
                return answer
            self._say(problem)

    def _program_lines(self, stop):
        """The lines for a program's stdin: the rest of the file, or the
        terminal's lines until end of input or until stop is set (the
        program has ended).
        """
        # Replaying: everything left, then end of file
        if self._pending is not None:
            pending, self._pending = self._pending, []
            for line in pending:
                yield line
            return
        # At the terminal: each line as it is typed
        while True:
            line = self._typed_line(stop)
            if line is None:
                return
            yield line

    def feed(self, runner, image, commands, cwd, alt=None):
        """Run `commands` in `image` with the runner, its stdin fed from
        these answers; each line is recorded once it has been sent. A
        typed line the program didn't take (it had ended) is kept for the
        next prompt, not lost. Returns the exit status.
        """
        stop = threading.Event()
        # At the terminal, unsent lines go back; replayed ones are dropped
        # (they were all meant for the program)
        unsent = self._hand_back if self._pending is None else None
        return runner.run(image, commands, cwd, alt=alt, stdin=self._program_lines(stop),
                          on_sent=self.lines.append, stop=stop, on_unsent=unsent)

    def text(self):
        """The record as an answers file's text."""
        return "".join(line + "\n" for line in [header(self.tool, self.emu, self.release)]
                       + self.lines)

    def save(self, run_dir, cwd=None):
        """Write the record to <run_dir>/emu_answers.txt, or, with no run
        dir (the run failed before it had one), to
        <cwd>/emu_answers.txt.partial. Returns the path written.
        """
        # Where: the run dir, else the current directory's .partial
        if run_dir is not None:
            path = os.path.join(run_dir, RECORD)
        else:
            path = os.path.join(cwd if cwd is not None else os.getcwd(), PARTIAL)
        # The header and the lines, UTF-8
        with open(path, "w", encoding="utf-8") as f:
            f.write(self.text())
        return path
