"""The Sampling Tool (samp) of `emu run`, as 1.2a's
emu/singularity/emu_samp.sh runs it, with the same prompt and message
texts:

- start: the banner, and Step 0's check that <inputs>/emu_ref exists;
- specify: Step 2's own questions (state or control; the source
  directory), giving isamp and the source directory;
- the here-steps (here_steps): emu.sh's tool_setup_dir and
  input_setup_dir, the banner, Step 1 (setup_samp.sh in the tools
  image), Step 2's questions, samp.x (fed the rest of the answers, the
  source directory bound at /inside_alt) and the moves of its files into
  <run dir>/temp.

The steps share a Context with: answers, runner, image (the tools
image), input_dir, public_dir and cwd (the run parent, where emu.sh
runs). They set isamp, source_dir, run_dir and temp_dir on it.

- the job steps (calculation_steps), run in <run dir>/temp by a
  scheduler: Step 3 (do_samp.x in the tools image, the source directory
  bound at /inside_alt), then on the host the `sed` of /inside_alt in
  samp.info to the source directory, ../output and the moves into it,
  and the "Results are in" message.

steps() gives them all, in 1.2a's order. EXAMPLE1_ANSWERS is the answers
file of 1.2a's reference example 1 (emu/tests/reference/answers/
1_samp.answers without emu.sh's two answers).

PUBLICDIR in 1.2a's texts is replaced by the directory given as
`public_dir` (where README_samp is). The input directory is used as the
string given (not resolved), so the paths shown, and those written to
samp.info later, match 1.2a's for the same path.
"""

import os
import shlex
import shutil

from emu.run import files
from emu.run.steps import Container, Here, JobStep, Shell

from . import ToolAbort

TOOL = "samp"
# What emu.lock holds while samp runs (emu.sh's name of the tool)
LOCK_TEXT = "Sampling Tool"
# samp has no batch job: it runs here, as in 1.2a (it takes seconds)
BATCH = False

# The texts of emu_samp.sh, exactly (PUBLICDIR filled in by `public`)
BANNER = [
    " ",
    "************************************",
    "    EMU Sampling Tool (singularity) ",
    "************************************",
    "",
    " The Sampling Tool extract time-series of a user specified variable ",
    " of the ECCO estimate. The variable can be either the model's state ",
    " or its control (forcing). ",
    " See PUBLICDIR/README_samp ",
]
ABORT_NO_INPUT = "ABORT: EMU Input for Sampling Tool not found;"
ABORT_RUN_SETUP = "Run PUBLICDIR/emu_input_setup.sh"
ABORT_TO_DOWNLOAD = "to download emu_ref."
# Not 1.2a's: how an `emu setup` install downloads the inputs (shown after
# 1.2a's lines, whose emu_input_setup.sh is not set up by `emu setup`)
FETCH_HINT = "(or, with this emu: emu inputs fetch --tools samp --dir {input_dir})"
STEP2 = "**** Step 2: Specification"
ASK_ISAMP = "Sample State (1) or Control (2) .... (1/2)?"
INVALID_ISAMP = "Invalid input. Enter 1 or 2."
SAMPLING_STATE = "   Sampling State ... "
SAMPLING_CONTROL = "   Sampling Control (forcing) ... "
DEFAULT_DIR = "By default, tool will sample EMU reference run from directory "
ASK_SOURCE = ("Press ENTER key to continue or enter an alternate directory if sampling "
              "another run ... ?")
DEFAULT_CHOSEN = " ... sampling default EMU reference run."
NO_DIR = "Directory "
NO_DIR_END = " does not exist."
ABORT_SAMP = "Aborting EMU Sampling Tool."
ALTERNATE_CHOSEN = " ... sampling alternate run in "

# What emu.sh writes into tool_setup_dir: emu_dir as the image sees it
CONTAINER_EMU_DIR = "/ecco"
# What emu_samp.sh writes into input_setup_dir before samp.x
CONTAINER_INPUT_DIR = "/emu_input_dir"

# Step 1 and samp.x's texts (shown by 1.2a's my_commands.sh and script)
STEP1 = ["**** Step 1: Tool Setup", "     Running setup_samp.sh"]
RUNNING_SAMP_X = "     Running samp.x"
NO_DIR_OUT = "ERROR: samp.dir_out not found. Aborting."

# The files samp.x leaves that go into <run dir>/temp, as emu_samp.sh moves
# them: plain moves, then the masks through misc_move_files.sh
TEMP_FILES = ("samp.info", "data.ecco", "samp.dir_out", "tool_setup_dir", "input_setup_dir")
MASK_PATTERNS = ("*mask_C", "*mask_S", "*mask_W")

# Step 3's texts, and do_samp.x's commands in the image (as my_commands.sh)
STEP3 = ["**** Step 3: Calculation", "     Running do_samp.x"]
DO_SAMP_LINES = ["ln -s ${emu_exe:-${emu_dir}/emu/exe}/do_samp.x .", "./do_samp.x /inside_alt"]
DO_SAMP_COMMANDS = "\n".join(DO_SAMP_LINES)
# 1.2a's my_commands.sh for Step 3, line by line
MY_COMMANDS = ["#!/bin/bash", "cd /inside_out"] + DO_SAMP_LINES

# The files do_samp.x and samp.x leave that go into ../output (moved with
# `mv` in this order, then the masks through the moves helper)
OUTPUT_FILES = ("data.ecco", "samp.info", "samp.out_*", "samp.step_*", "samp.txt")

# The end message's frame
RESULTS_FRAME = "********************************************"

# The answers file of reference example 1 (package data)
EXAMPLE1_ANSWERS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "answers",
                                "samp_example1.txt")

# The default source directories under the inputs, for state (1) and control (2)
DEFAULT_SOURCES = {"1": "emu_ref/diags",
                   "2": "forcing/other/flux-forced/forcing_weekly"}


def public(text, public_dir):
    """A 1.2a text with PUBLICDIR replaced by public_dir."""
    return text.replace("PUBLICDIR", public_dir)


def echo_words(text):
    """What bash's echo shows for an unquoted ${var}: its words joined by
    one blank.
    """
    return " ".join(text.split())


def start(answers, input_dir, public_dir):
    """The banner, then Step 0: abort (ToolAbort, status 1, after 1.2a's
    message) when <input_dir>/emu_ref is not a directory.
    """
    # The banner, as emu_samp.sh shows it
    for line in BANNER:
        answers.say(public(line, public_dir))

    # Step 0: samp needs the inputs' emu_ref
    emu_ref = input_dir + "/emu_ref"
    if not os.path.isdir(emu_ref):
        for line in [" ", ABORT_NO_INPUT, echo_words(emu_ref),
                     public(ABORT_RUN_SETUP, public_dir), ABORT_TO_DOWNLOAD,
                     FETCH_HINT.format(input_dir=shlex.quote(input_dir))]:
            answers.say(line)
        raise ToolAbort(f"EMU Input for Sampling Tool not found: {emu_ref}")


def check_isamp(answer):
    """The state/control check: None for 1 or 2, else 1.2a's message."""
    return None if answer in ("1", "2") else INVALID_ISAMP


def default_source_dir(input_dir, isamp):
    """The default source directory for isamp ("1" state, "2" control),
    under the input directory string as given.
    """
    return input_dir + "/" + DEFAULT_SOURCES[isamp]


def specify(answers, input_dir, cwd=None):
    """Step 2's bash questions: state or control (asked again until 1 or
    2), then the source directory (Enter: the default; else an existing
    directory, resolved relative to cwd as `readlink -f` does; one that
    doesn't exist aborts with status 1). Returns (isamp, source_dir).
    """
    cwd = os.getcwd() if cwd is None else cwd
    # The step's heading
    answers.say(" ")
    answers.say(STEP2)

    # State (1) or control (2), asked until one of them
    answers.say(" ")
    isamp = answers.ask(ASK_ISAMP, check_isamp)
    answers.say(SAMPLING_STATE if isamp == "1" else SAMPLING_CONTROL)
    source_dir = default_source_dir(input_dir, isamp)

    # The source directory: the default shown, Enter keeps it
    answers.say(" ")
    answers.say(DEFAULT_DIR)
    answers.say(echo_words(source_dir))
    answers.say(" ")
    typed = answers.ask(ASK_SOURCE)
    if not typed:
        answers.say(" ")
        answers.say(DEFAULT_CHOSEN)
        return isamp, source_dir

    # A typed directory must exist (relative to cwd); else abort as 1.2a
    candidate = os.path.join(cwd, typed)
    if not os.path.isdir(candidate):
        answers.say(NO_DIR + " " + echo_words(typed) + " " + NO_DIR_END)
        answers.say(ABORT_SAMP)
        answers.say(" ")
        raise ToolAbort(f"Directory {typed} does not exist.")

    # An existing one is used fully resolved, as readlink -f gives it
    answers.say(ALTERNATE_CHOSEN)
    source_dir = os.path.realpath(candidate)
    answers.say(echo_words(source_dir))
    return isamp, source_dir


def write_setup_dirs(cwd, input_dir):
    """What emu.sh writes before its menu: ./tool_setup_dir (the EMU dir
    as the image sees it, /ecco) and ./input_setup_dir (the input
    directory string as given).
    """
    # One line each, as `echo ... > file` writes them
    for name, value in (("tool_setup_dir", CONTAINER_EMU_DIR), ("input_setup_dir", input_dir)):
        with open(os.path.join(cwd, name), "w") as f:
            f.write(value + "\n")


def setup(ctx):
    """Step 1: setup_samp.sh in the tools image (it copies samp.x and
    data.ecco_adj into the run parent); ToolAbort if it fails.
    """
    # The texts 1.2a's my_commands.sh shows first
    ctx.answers.say(" ")
    for line in STEP1:
        ctx.answers.say(line)
    # The script, from the bound EMU dir, run in the run parent
    status = ctx.runner.run(ctx.image, "${emu_dir}/emu/setup_samp.sh", ctx.cwd)
    if status != 0:
        raise ToolAbort(f"setup_samp.sh failed (exit status {status})", status=status)


def run_samp_x(ctx):
    """samp.x in the tools image: input_setup_dir reset to the container's
    input path, then `./samp.x <isamp> /inside_alt` with the source dir
    bound at /inside_alt and stdin fed from the answers; ToolAbort if it
    fails.
    """
    ctx.answers.say(RUNNING_SAMP_X)
    # input_setup_dir as samp.x sees the inputs, in the image
    with open(os.path.join(ctx.cwd, "input_setup_dir"), "w") as f:
        f.write(CONTAINER_INPUT_DIR + "\n")
    # samp.x with its own questions answered from the same answers
    status = ctx.answers.feed(ctx.runner, ctx.image, f"./samp.x {ctx.isamp} /inside_alt",
                              ctx.cwd, alt=ctx.source_dir)
    if status != 0:
        hint = "; when replaying, the answers file may be too short" if ctx.answers.source else ""
        raise ToolAbort(f"samp.x failed (exit status {status}{hint})", status=status)


def move_to_temp(ctx):
    """emu_samp.sh's moves after samp.x: the run dir is line 1 of
    samp.dir_out (relative to the run parent; line 2, a container path,
    is not used); samp.x's files go to <run dir>/temp, the masks through
    the moves helper. objf_mask_T, samp.x and data.ecco_adj stay.
    """
    # samp.dir_out's first line, trimmed as `read` does
    dir_out = os.path.join(ctx.cwd, "samp.dir_out")
    if not os.path.isfile(dir_out):
        ctx.answers.say(NO_DIR_OUT)
        raise ToolAbort("samp.dir_out not found")
    with open(dir_out) as f:
        first = f.readline().strip()
    ctx.run_dir = os.path.join(ctx.cwd, first)
    ctx.temp_dir = os.path.join(ctx.run_dir, "temp")

    # The plain moves (each must exist, as `mv` under bash -e)
    for name in TEMP_FILES:
        path = os.path.join(ctx.cwd, name)
        if not os.path.lexists(path):
            raise ToolAbort(f"mv: cannot stat './{name}': No such file or directory")
        shutil.move(path, os.path.join(ctx.temp_dir, name))

    # The masks, as misc_move_files.sh moves them (links' targets copied)
    for pattern in MASK_PATTERNS:
        files.move_files(ctx.cwd, ctx.temp_dir, pattern)


def _setup_dirs(ctx):
    """The here-step writing emu.sh's two files in the run parent."""
    write_setup_dirs(ctx.cwd, ctx.input_dir)


def _start(ctx):
    """The here-step showing the banner and checking emu_ref."""
    start(ctx.answers, ctx.input_dir, ctx.public_dir)


def _specify(ctx):
    """The here-step asking Step 2's questions; sets isamp and source_dir."""
    ctx.isamp, ctx.source_dir = specify(ctx.answers, ctx.input_dir, cwd=ctx.cwd)


def sed_replacement(text):
    """text escaped for the replacement of a sed `s|...|...|` command."""
    # The backslash first, then the delimiter and the whole-match sign
    for char in ("\\", "|", "&"):
        text = text.replace(char, "\\" + char)
    return text


def echo_line(text):
    """A bash line showing text as is."""
    return "echo " + shlex.quote(text)


def calculation_parts(ctx):
    """Step 3 and the output, as the parts of the job (run in
    <run dir>/temp): the messages, do_samp.x in the tools image with the
    source dir at /inside_alt, then on the host the sed of samp.info
    (/inside_alt -> the source dir string), mkdir ../output, the moves
    and the "Results are in" message (the last line of samp.dir_out).
    """
    # Step 3's messages, and my_commands.sh written as 1.2a writes it (a
    # record in temp/, as 1.2a leaves it; the runner runs the same commands)
    parts = [Shell("\n".join([echo_line(line) for line in [" "] + STEP3]
                             + ["rm -f my_commands.sh",
                                "printf '%s\\n' " + " ".join(
                                    shlex.quote(line) for line in MY_COMMANDS)
                                + " > my_commands.sh",
                                "chmod +x my_commands.sh"])),
             # do_samp.x in the tools image, the source dir at /inside_alt
             Container(ctx.image, DO_SAMP_COMMANDS, alt=ctx.source_dir)]
    # The source dir in samp.info, then output/ and the plain moves
    expression = "s| /inside_alt| " + sed_replacement(ctx.source_dir) + "|g"
    lines = ["sed -i " + shlex.quote(expression) + " samp.info", "mkdir ../output"]
    lines += ["mv %s ../output" % name for name in OUTPUT_FILES]
    parts.append(Shell("\n".join(lines)))
    # The masks, as misc_move_files.sh moves them
    for pattern in MASK_PATTERNS:
        parts.append(Shell(files.bash_snippet("./", "../output", pattern)))
    # Where the results are, as emu_samp.sh says it
    parts.append(Shell("\n".join([
        echo_line(" "),
        "dum=$(tail -n 1 samp.dir_out)",
        echo_line(RESULTS_FRAME),
        'echo "    Results are in" $dum',
        echo_line(RESULTS_FRAME),
        echo_line(" ")])))
    return parts


def calculation_steps():
    """samp's job steps: Step 3 and the output (calculation_parts)."""
    return [JobStep("calculation", calculation_parts)]


def steps():
    """All of samp's steps, in 1.2a's order: the here-steps, then the job."""
    return here_steps() + calculation_steps()


def here_steps():
    """samp's here-steps, in 1.2a's order (emu.sh, then emu_samp.sh up to
    the moves into temp/).
    """
    return [Here("setup_dirs", _setup_dirs), Here("start", _start), Here("setup", setup),
            Here("specify", _specify), Here("samp.x", run_samp_x),
            Here("move_to_temp", move_to_temp)]
