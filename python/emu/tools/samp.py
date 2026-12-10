"""The Sampling Tool (samp) of `emu run`, as 1.2a's
emu/singularity/emu_samp.sh runs it, with the same prompt and message
texts:

- start: the banner, and Step 0's check that <inputs>/emu_ref exists;
- specify: Step 2's own questions (state or control; the source
  directory), giving isamp and the source directory.

Later: the setup step, samp.x (fed the rest of the answers), the moves
into the run directory, and the job steps (do_samp.x, output/).

PUBLICDIR in 1.2a's texts is replaced by the directory given as
`public_dir` (where README_samp is). The input directory is used as the
string given (not resolved), so the paths shown, and those written to
samp.info later, match 1.2a's for the same path.
"""

import os

from . import ToolAbort

TOOL = "samp"
# What emu.lock holds while samp runs (emu.sh's name of the tool)
LOCK_TEXT = "Sampling Tool"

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
                     public(ABORT_RUN_SETUP, public_dir), ABORT_TO_DOWNLOAD]:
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
