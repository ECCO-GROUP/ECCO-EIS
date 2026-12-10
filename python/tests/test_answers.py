"""Tests of the answers (emu.run.answers): Python prompts asked at a
terminal or replayed from a file, a program's stdin fed (and recorded)
through the runner, the answers file header checked, and the record
written to the run directory or to ./emu_answers.txt.partial.
"""

import io
import os
import threading
import time

import pytest

import fakes
from emu.run.answers import (Answers, AnswersError, PARTIAL, RECORD, header,
                             read_answers_file)
from emu.run.runner import SingularityRunner

HEADER = "# emu answers v1 tool=samp emu=v2.0 release=v4r4-llc90-flux"


def one_or_two(answer):
    """samp's state/control check: None when good, else the message."""
    return None if answer in ("1", "2") else "Invalid input. Enter 1 or 2."


def terminal_answers(text):
    """Answers for samp reading the terminal `text`, and its screen."""
    screen = io.StringIO()
    answers = Answers("samp", "v2.0", "v4r4-llc90-flux", terminal=io.StringIO(text),
                      out=screen)
    return answers, screen


def write_file(path, lines, head=HEADER):
    """An answers file: the header, then one line per answer."""
    path.write_text("".join(line + "\n" for line in [head] + lines), encoding="utf-8")
    return path


# --- the header ---

def test_header_line():
    assert header("samp", "v2.0", "v4r4-llc90-flux") == HEADER


def test_file_read_after_header(tmp_path):
    path = write_file(tmp_path / "a.txt", ["1", "", "m"])
    assert read_answers_file(path, "samp", "v2.0", "v4r4-llc90-flux") == ["1", "", "m"]


def test_file_wrong_tool_refused(tmp_path):
    path = write_file(tmp_path / "a.txt", ["1"], HEADER.replace("tool=samp", "tool=fgrd"))
    with pytest.raises(AnswersError, match="fgrd"):
        read_answers_file(path, "samp", "v2.0", "v4r4-llc90-flux")


def test_file_wrong_release_refused(tmp_path):
    path = write_file(tmp_path / "a.txt", ["1"],
                      HEADER.replace("release=v4r4-llc90-flux", "release=v5-llc270"))
    with pytest.raises(AnswersError, match="v5-llc270"):
        read_answers_file(path, "samp", "v2.0", "v4r4-llc90-flux")


def test_file_other_emu_version_warned(tmp_path):
    path = write_file(tmp_path / "a.txt", ["1"], HEADER.replace("emu=v2.0", "emu=v1.9"))
    warnings = []
    lines = read_answers_file(path, "samp", "v2.0", "v4r4-llc90-flux", warn=warnings.append)
    assert lines == ["1"]
    assert len(warnings) == 1 and "v1.9" in warnings[0] and "v2.0" in warnings[0]


def test_file_without_header_refused(tmp_path):
    path = tmp_path / "a.txt"
    path.write_text("1\n\nm\n")
    with pytest.raises(AnswersError, match="header"):
        read_answers_file(path, "samp", "v2.0", "v4r4-llc90-flux")


def test_missing_file_refused(tmp_path):
    with pytest.raises(AnswersError, match="nope.txt"):
        read_answers_file(tmp_path / "nope.txt", "samp", "v2.0", "v4r4-llc90-flux")


# --- ask, at a terminal ---

def test_ask_terminal_reasks_bad_answer():
    answers, screen = terminal_answers("3\n  2 \n")
    question = "Sample State (1) or Control (2) .... (1/2)?"
    assert answers.ask(question, one_or_two) == "2"
    # Asked twice, the message in between; both lines recorded (trimmed)
    assert screen.getvalue() == (question + "\nInvalid input. Enter 1 or 2.\n" + question + "\n")
    assert answers.lines == ["3", "2"]


def test_ask_terminal_enter_is_empty_answer():
    answers, _ = terminal_answers("\n")
    assert answers.ask("Press ENTER key ...") == ""
    assert answers.lines == [""]


def test_ask_terminal_end_of_input_stops():
    answers, _ = terminal_answers("3\n")
    with pytest.raises(AnswersError, match=r"end of input.*\(1/2\)\?"):
        answers.ask("Sample State (1) or Control (2) .... (1/2)?", one_or_two)


# --- ask, from a file ---

def test_ask_file_takes_lines_in_order(tmp_path):
    path = write_file(tmp_path / "a.txt", ["1", "", "m"])
    screen = io.StringIO()
    answers = Answers.from_file(path, "samp", "v2.0", "v4r4-llc90-flux", out=screen)
    assert answers.ask("first?", one_or_two) == "1"
    assert answers.ask("second?") == ""
    # The questions and the answers taken are shown
    assert screen.getvalue() == "first?\n1\nsecond?\n\n"
    assert answers.lines == ["1", ""]


def test_ask_file_out_of_lines_names_prompt(tmp_path):
    path = write_file(tmp_path / "a.txt", ["1"])
    answers = Answers.from_file(path, "samp", "v2.0", "v4r4-llc90-flux", out=io.StringIO())
    answers.ask("first?")
    with pytest.raises(AnswersError, match=r"too short.*Press ENTER"):
        answers.ask("Press ENTER key to continue ...?")


def test_ask_file_bad_answer_reasks_from_next_line(tmp_path):
    path = write_file(tmp_path / "a.txt", ["x", "2"])
    answers = Answers.from_file(path, "samp", "v2.0", "v4r4-llc90-flux", out=io.StringIO())
    assert answers.ask("(1/2)?", one_or_two) == "2"


# --- feeding a program through the runner ---

@pytest.fixture
def world(tmp_path, monkeypatch):
    """A fake tools image, inputs and run dir, the fake singularity on PATH."""
    image = fakes.make_tools_image(tmp_path / "images")
    inputs = fakes.make_inputs(tmp_path / "inputs")
    emu_dir = tmp_path / "prefix" / "ECCO-EIS" / "emu"
    emu_dir.mkdir(parents=True)
    run = tmp_path / "run"
    run.mkdir()
    bin_dir = tmp_path / "bin"
    fakes.install_singularity(bin_dir)
    for key, value in fakes.fake_env(bin_dir).items():
        monkeypatch.setenv(key, value)

    class World:
        pass
    w = World()
    w.image, w.run = str(image), run
    w.runner = SingularityRunner(str(emu_dir), str(inputs))
    return w


def test_feed_file_lines_to_program(world, tmp_path):
    w = world
    path = write_file(tmp_path / "a.txt", ["1", "a", "", "b"])
    answers = Answers.from_file(path, "samp", "v2.0", "v4r4-llc90-flux", out=io.StringIO())
    answers.ask("(1/2)?", one_or_two)
    # The rest goes to the program, untrimmed, then end of file
    script = "while IFS= read -r x; do echo \"[$x]\" >> got.txt; done"
    status = answers.feed(w.runner, w.image, script, str(w.run))
    assert status == 0
    assert (w.run / "got.txt").read_text() == "[a]\n[]\n[b]\n"
    assert answers.lines == ["1", "a", "", "b"]


def test_feed_terminal_recorded_line_by_line_and_eof_closes(world):
    w = world
    read_fd, write_fd = os.pipe()
    terminal = os.fdopen(read_fd, "r")
    typed = os.fdopen(write_fd, "w")
    answers = Answers("samp", "v2.0", "v4r4-llc90-flux", terminal=terminal,
                      out=io.StringIO())
    got = w.run / "got.txt"

    def typist():
        # Type each line only once the program has the one before (so each
        # was flushed to it), then end of input
        for n, line in enumerate(["m", " 2 ", "9"]):
            deadline = time.time() + 10
            while n and (not got.exists() or len(got.read_text().splitlines()) < n):
                assert time.time() < deadline
                time.sleep(0.01)
            typed.write(line + "\n")
            typed.flush()
        typed.close()
    thread = threading.Thread(target=typist, daemon=True)
    thread.start()
    script = ("while IFS= read -r x; do echo \"[$x]\" >> got.txt; done\n"
              "echo eof >> got.txt")
    status = answers.feed(w.runner, w.image, script, str(w.run))
    thread.join(timeout=10)
    assert status == 0
    # Program lines are passed as typed (not trimmed); the pipe was closed
    assert got.read_text() == "[m]\n[ 2 ]\n[9]\neof\n"
    assert answers.lines == ["m", " 2 ", "9"]
    terminal.close()


def test_feed_nothing_recorded_after_program_exits(world):
    w = world
    read_fd, write_fd = os.pipe()
    terminal = os.fdopen(read_fd, "r")
    typed = os.fdopen(write_fd, "w")
    answers = Answers("samp", "v2.0", "v4r4-llc90-flux", terminal=terminal,
                      out=io.StringIO())
    typed.write("one\n")
    typed.flush()

    def late():
        # A line typed after the program has gone
        deadline = time.time() + 10
        while not (w.run / "gone").exists():
            assert time.time() < deadline
            time.sleep(0.01)
        time.sleep(0.3)
        typed.write("late\n")
        typed.flush()
    thread = threading.Thread(target=late, daemon=True)
    thread.start()
    status = answers.feed(w.runner, w.image, "read -r x; touch gone; exit 0", str(w.run))
    assert status == 0
    thread.join(timeout=10)
    time.sleep(0.3)
    assert answers.lines == ["one"]
    typed.close()
    terminal.close()


# --- the record ---

def test_save_to_run_dir(tmp_path):
    answers, _ = terminal_answers("1\n\n")
    answers.ask("a?")
    answers.ask("b?")
    temp = tmp_path / "emu_samp_x" / "temp"
    temp.mkdir(parents=True)
    path = answers.save(str(temp))
    assert path == str(temp / RECORD)
    assert (temp / RECORD).read_text(encoding="utf-8") == HEADER + "\n1\n\n"
    # A saved record replays to the same answers
    assert read_answers_file(path, "samp", "v2.0", "v4r4-llc90-flux") == ["1", ""]


def test_save_partial_when_no_run_dir(tmp_path):
    answers, _ = terminal_answers("1\n")
    answers.ask("a?")
    path = answers.save(None, cwd=str(tmp_path))
    assert path == str(tmp_path / PARTIAL)
    assert PARTIAL == "emu_answers.txt.partial"
    assert (tmp_path / PARTIAL).read_text(encoding="utf-8") == HEADER + "\n1\n"


def test_line_typed_after_program_goes_to_next_prompt(world):
    # One reader for the terminal: a line typed once the program has
    # ended isn't swallowed by a reader left behind; the next prompt gets it
    w = world
    read_fd, write_fd = os.pipe()
    terminal = os.fdopen(read_fd, "r")
    typed = os.fdopen(write_fd, "w")
    answers = Answers("samp", "v2.0", "v4r4-llc90-flux", terminal=terminal,
                      out=io.StringIO())
    typed.write("one\n")
    typed.flush()
    status = answers.feed(w.runner, w.image, "read -r x; exit 0", str(w.run))
    assert status == 0
    # Typed after the program has gone: given to the bash-style prompt
    typed.write("after\n")
    typed.flush()
    assert answers.ask("next?") == "after"
    assert answers.lines == ["one", "after"]
    typed.close()
    terminal.close()



def test_line_read_but_not_taken_is_handed_back():
    # A line the runner took from the terminal but couldn't send (the
    # program had ended) is given to the next prompt, not lost
    answers, _ = terminal_answers("one\ntwo\nthree\n")

    class Runner:
        def run(self, image, commands, cwd, alt=None, stdin=None, on_sent=None, stop=None,
                on_unsent=None):
            # Sends one line, then finds the program gone with the next
            lines = iter(stdin)
            on_sent(next(lines))
            on_unsent(next(lines))
            stop.set()
            return 0
    assert answers.feed(Runner(), "img", "x", ".") == 0
    assert answers.ask("a?") == "two"
    assert answers.ask("b?") == "three"
    assert answers.lines == ["one", "two", "three"]


def test_backslash_kept_unlike_bash_read():
    # Documented difference from 1.2a's `read` (no -r): only trimmed
    answers, _ = terminal_answers("  my\\ dir  \n")
    assert answers.ask("dir?") == "my\\ dir"
