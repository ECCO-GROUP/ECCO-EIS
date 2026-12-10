"""Tests of the shared test fakes (tests/fakes/): the fake samp.x and
do_samp.x ask and write like the real programs (as in Phase 0's example
1 run directory), also when run through the fake singularity.
"""

import os
import shutil
import subprocess
import struct
from pathlib import Path

import pytest

import fakes

REPO = Path(__file__).resolve().parents[2]
DATA_ECCO_ADJ = REPO / "emu" / "data.ecco_adj"

# Phase 0 example 1's data.ecco (output/data.ecco), the fake must match it
EXAMPLE1_DATA_ECCO = """#
#
# ******************
# ECCO cost function
# ******************
#
 &ECCO_COST_NML
#
 /
#
 &ECCO_GENCOST_NML
  gencost_avgperiod(1)  = 'month',
  gencost_barfile(1)='m_boxmean_obp'
  gencost_mask(1)='objf_1_mask_'
  gencost_name(1) = 'boxmean',
  gencost_msk_is3d(1)=.FALSE.,
  mult_gencost(1)=   1.0000E+00            ,
 /
#
"""

# The end of Phase 0 example 1's samp.info (after the source line; some
# lines end in a blank, as samp.x writes them)
EXAMPLE1_INFO_TAIL = "\n".join([
    "", "   fmd = m", "   ==> Sampling MONTHLY means ... ", "",
    "------------------", "OBJF variable #  1", "   iobjf =  2",
    "    --> OBJF variable : OBP (equivalent sea level m)", "",
    "   ifunc =  1", "   ... OBJF will be a scaled VARIABLE at a point", "",
    "   i.e., MULT * VARIABLE ", "",
    "   pert_i, pert_j = 45   585", "    --> OBJF model grid location (i,j).", "",
    "   long(E), lat(N) =     52.0     89.7", "",
    "   ... OBJF will be relative to global mean", "",
    "   amult =   1.0000E+00", "    --> OBJF Scaling factor. ", "", ""])

@pytest.fixture
def world(tmp_path):
    """A fake tools image, inputs, the fake singularity, and a run parent
    set up as setup_samp.sh leaves it (samp.x, data.ecco_adj).
    """
    image = fakes.make_tools_image(tmp_path / "images")
    inputs = fakes.make_inputs(tmp_path / "inputs")
    bin_dir = tmp_path / "bin"
    fakes.install_singularity(bin_dir)
    run = tmp_path / "run"
    run.mkdir()
    root = Path(Path(str(image) + ".root").read_text())
    shutil.copy(str(root / "exe" / "samp.x"), str(run / "samp.x"))
    shutil.copyfile(str(DATA_ECCO_ADJ), str(run / "data.ecco_adj"))

    class World:
        pass
    w = World()
    w.image, w.inputs, w.bin, w.run, w.root = image, inputs, bin_dir, run, root
    w.log = tmp_path / "exec.log"
    return w


def _exec(w, command, answers="", alt=None, cwd=None, **extra):
    """`singularity exec` (the fake) of a command line, as the runner will."""
    cwd = cwd or w.run
    alt = alt or (w.inputs / "emu_ref" / "diags")
    args = ["singularity", "exec", "--bind", "%s:/emu_input_dir:ro" % w.inputs,
            "--bind", "%s:/inside_out" % cwd, "--bind", "%s:/inside_alt:ro" % alt,
            str(w.image), "bash", "-c", command]
    return subprocess.run(args, input=answers, capture_output=True, text=True, cwd=str(cwd),
                          env=fakes.fake_env(w.bin, w.log, **extra))


def _samp(w, answers=None, **extra):
    """Run the fake samp.x 1 /inside_alt as emu_samp.sh does."""
    (w.run / "input_setup_dir").write_text("/emu_input_dir\n")
    answers = fakes.SAMP_EXAMPLE1 if answers is None else answers
    return _exec(w, "cd /inside_out\n./samp.x 1 /inside_alt",
                 "".join(a + "\n" for a in answers), **extra)


def test_samp_example1_files(world):
    w = world
    r = _samp(w)
    assert r.returncode == 0, r.stdout + r.stderr
    # The prompts, in samp.x's order and words
    out = r.stdout
    for text in ("State will be sampled from : /inside_alt",
                 "Select Monthly or Daily mean ... (m/d)?",
                 "Choose OBFJ variable (v in Eq 1 of Guide) # 1 ... (1-5)?",
                 "Choose either VARIABLE at a point (1) or VARIABLE weighted in space (2)",
                 "or 9 to select by longitude/latitude ... (1 or 9)?",
                 "...... Chosen point is (i,j) = 45   585",
                 "Should value at point be relative to global mean ... (enter 1 for yes)?",
                 "Enter scaling factor (alpha in Eq 1 of Guide)... ?",
                 "Sampling Tool output will be in : emu_samp_m_2_45_585_1"):
        assert text in out, text
    # samp.dir_out: relative, container path, output
    assert (w.run / "samp.dir_out").read_text() == (
        "emu_samp_m_2_45_585_1\n/inside_out/emu_samp_m_2_45_585_1/temp\n"
        "emu_samp_m_2_45_585_1/output\n")
    assert (w.run / "emu_samp_m_2_45_585_1" / "temp").is_dir()
    # data.ecco as Phase 0's; data.ecco_adj kept
    assert (w.run / "data.ecco").read_text() == EXAMPLE1_DATA_ECCO
    assert (w.run / "data.ecco_adj").read_text() == DATA_ECCO_ADJ.read_text()
    # samp.info with the literal /inside_alt source
    info = (w.run / "samp.info").read_text()
    assert info.startswith("***********************\nOutput of samp.f\n")
    assert "\n\nState sampled from   /inside_alt\n\n" in info
    assert info.endswith(EXAMPLE1_INFO_TAIL)
    # The masks: T (312 real*4), the link to it, and a native 2-D C mask
    assert (w.run / "objf_mask_T").stat().st_size == 312 * 4
    assert os.readlink(str(w.run / "objf_1_mask_T")) == "objf_mask_T"
    mask = w.run / "objf_1_mask_C"
    assert not mask.is_symlink() and mask.stat().st_size == 90 * 1170 * 4
    values = struct.unpack(">%df" % (90 * 1170), mask.read_bytes())
    assert values[584 * 90 + 44] == 1.0
    # It ran through the fake singularity with the binds
    assert "/inside_alt:ro" in w.log.read_text()


@pytest.mark.parametrize("cut", range(len(fakes.SAMP_EXAMPLE1)))
def test_samp_stops_at_end_of_input(world, cut):
    r = _samp(world, fakes.SAMP_EXAMPLE1[:cut])
    assert r.returncode != 0
    assert "End of file" in r.stderr
    assert not (world.run / "samp.dir_out").exists()


def test_samp_reasks_bad_choices(world):
    # A bad m/d answer and a bad point/area choice are asked again
    answers = ["x", "m", "2", "5", "1", "9", "0", "90", "1", "1", "0"]
    r = _samp(world, answers)
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.stdout.count("Select Monthly or Daily mean") == 2
    assert "Invalid choice" in r.stdout
    assert r.stdout.count("VARIABLE weighted in space (2) ... (1/2)?") == 2


def test_samp_needs_the_grid(world):
    (world.inputs / "emu_ref" / "XC.data").unlink()
    r = _samp(world)
    assert "/emu_input_dir/emu_ref/XC.data" in r.stdout and "does not exist" in r.stdout
    assert not (world.run / "samp.dir_out").exists()


def test_samp_mask_as_a_symlink(world):
    r = _samp(world, FAKE_SAMP_MASK_LINK="my_mask")
    assert r.returncode == 0, r.stderr
    mask = world.run / "objf_1_mask_C"
    assert mask.is_symlink() and os.readlink(str(mask)) == "my_mask"
    assert (world.run / "my_mask").stat().st_size == 90 * 1170 * 4


def test_samp_existing_run_dir_is_renamed(world):
    (world.run / "emu_samp_m_2_45_585_1").mkdir()
    r = _samp(world)
    assert r.returncode == 0, r.stderr
    first = (world.run / "samp.dir_out").read_text().splitlines()[0]
    assert first.startswith("emu_samp_m_2_45_585_1_") and (world.run / first / "temp").is_dir()


def test_samp_control(world):
    w = world
    (w.run / "input_setup_dir").write_text("/emu_input_dir\n")
    r = _exec(w, "cd /inside_out\n./samp.x 2 /inside_alt", "3\n1\n1\n10\n20\n0\n2\n0\n")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "Control sampled from   /inside_alt" in (w.run / "samp.info").read_text()
    data = (w.run / "data.ecco").read_text()
    assert "'week'" in data and "barfile(1)='dummy_qnet'" in data
    assert (w.run / "samp.dir_out").read_text().startswith("emu_samp_w_3_10_20_1\n")


def _moves(run, rundir, pattern_dirs=("C", "S", "W")):
    """emu_samp.sh's moves into temp/ (plain files only, for these tests)."""
    for name in ("samp.info", "data.ecco", "samp.dir_out", "input_setup_dir"):
        os.rename(str(run / name), str(rundir / name))
    for p in run.iterdir():
        if p.name[-6:] in tuple("mask_" + c for c in pattern_dirs):
            os.rename(str(p), str(rundir / p.name))


def test_do_samp_after_samp(world):
    w = world
    assert _samp(w).returncode == 0
    rundir = w.run / "emu_samp_m_2_45_585_1" / "temp"
    _moves(w.run, rundir)
    r = _exec(w, "cd /inside_out\nln -s ${emu_exe:-${emu_dir}/emu/exe}/do_samp.x .\n"
                 "./do_samp.x /inside_alt", cwd=rundir)
    assert r.returncode == 0, r.stdout + r.stderr
    assert " inputdir read : /inside_alt" in r.stdout and "Mask file : objf_1_mask_C" in r.stdout
    assert "at (i,j) =   45   585" in r.stdout
    n = len(fakes.STATE_STEPS)
    # samp.dum_data lists the files with the container path, as `ls` gives it
    assert (rundir / "samp.dum_data").read_text().splitlines() == [
        "/inside_alt/state_2d_set1_mon.%010d.data" % s for s in fakes.STATE_STEPS]
    assert (rundir / ("samp.out_%d" % n)).stat().st_size == 4 * (n + 1)
    assert struct.unpack(">%di" % n, (rundir / ("samp.step_%d" % n)).read_bytes()) == \
        fakes.STATE_STEPS
    lines = (rundir / "samp.txt").read_text().splitlines()
    assert lines[0] == "  time(hr)                 sample" and len(lines) == n + 1
    assert lines[1].startswith("       732     ")
    # The link the job makes (to the image's do_samp.x, by a container-only path)
    assert (rundir / "do_samp.x").is_symlink()


def test_do_samp_needs_its_mask(world):
    w = world
    assert _samp(w).returncode == 0
    rundir = w.run / "emu_samp_m_2_45_585_1" / "temp"
    _moves(w.run, rundir, pattern_dirs=())
    r = _exec(w, "cd /inside_out\n%s/exe/do_samp.x /inside_alt" % w.root, cwd=rundir)
    assert r.returncode == 1 and "File does not exist ... objf_1_mask_C" in r.stdout
