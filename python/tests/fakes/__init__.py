"""Shared test fakes: a fake `singularity`, a fake `qsub`, fake samp.x /
do_samp.x and the small trees they work on (an image root, an inputs
directory), so no test runs a real container, EMU program or job.

Tests import this as `fakes` (pytest puts python/tests on sys.path).
"""

import os
import shutil
import struct
import sys
from pathlib import Path

# Where the fake programs live
FAKES = Path(__file__).resolve().parent
SINGULARITY = FAKES / "singularity"
QSUB = FAKES / "qsub"

# Example 1's answers to samp.x (after the bash prompts): monthly, OBP,
# a point by lon/lat 0, 90, relative to the global mean, scale 1, end
SAMP_EXAMPLE1 = ["m", "2", "1", "9", "0", "90", "1", "1", "0"]

# Time steps of the fake monthly state files (the first ones of V4r4)
STATE_STEPS = (732, 1428, 2172, 2892)

TOOLS_LABELS = ("org.ecco.emu.image: tools\norg.ecco.emu.release: v4r4-llc90-flux\n"
                "org.ecco.emu.version: vT\n")


def install_singularity(bin_dir):
    """Put the fake `singularity` into bin_dir; returns its path."""
    bin_dir = Path(bin_dir)
    bin_dir.mkdir(parents=True, exist_ok=True)
    target = bin_dir / "singularity"
    shutil.copyfile(SINGULARITY, target)
    target.chmod(0o755)
    return target


def install_qsub(bin_dir):
    """Put the fake `qsub` into bin_dir; returns its path."""
    bin_dir = Path(bin_dir)
    bin_dir.mkdir(parents=True, exist_ok=True)
    target = bin_dir / "qsub"
    shutil.copyfile(QSUB, target)
    target.chmod(0o755)
    return target


def _program(path, script):
    """An executable at path that runs one of the fake Python programs
    with this Python (the tests' venv).
    """
    path.write_text('#!/bin/bash\nexec "%s" "%s" "$@"\n' % (sys.executable, FAKES / script))
    path.chmod(0o755)


def make_tools_image(directory, name="emu-tools-test.sif", labels=TOOLS_LABELS):
    """A fake tools image: the file `name` (with .labels and .root, as the
    fake singularity reads them) and a root whose exe/ holds the fake
    samp.x and do_samp.x. Returns the image path.
    """
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    image = directory / name
    image.write_text("sif")
    root = directory / ("root_" + name)
    (root / "exe").mkdir(parents=True, exist_ok=True)
    _program(root / "exe" / "samp.x", "samp_x.py")
    _program(root / "exe" / "do_samp.x", "do_samp_x.py")
    Path(str(image) + ".root").write_text(str(root))
    Path(str(image) + ".labels").write_text(labels)
    return image


def make_inputs(directory, steps=STATE_STEPS):
    """A small EMU inputs directory: emu_ref/ with the grid file samp.x
    checks, emu_ref/diags/ with monthly state files for `steps`, and the
    weekly forcing directory (empty). Returns its path.
    """
    directory = Path(directory)
    ref = directory / "emu_ref"
    (ref / "diags").mkdir(parents=True, exist_ok=True)
    (ref / "XC.data").write_bytes(struct.pack(">f", 0.0))
    for step in steps:
        (ref / "diags" / ("state_2d_set1_mon.%010d.data" % step)).write_bytes(b"\0" * 8)
    (directory / "forcing" / "other" / "flux-forced" / "forcing_weekly").mkdir(
        parents=True, exist_ok=True)
    return directory


def fake_env(bin_dir, exec_log=None, **extra):
    """os.environ with bin_dir first on PATH (and FAKE_EXEC_LOG, extras)."""
    env = dict(os.environ, PATH="%s%s%s" % (bin_dir, os.pathsep, os.environ["PATH"]))
    env.pop("emu_exe", None)
    if exec_log is not None:
        env["FAKE_EXEC_LOG"] = str(exec_log)
    env.update({k: str(v) for k, v in extra.items()})
    return env
