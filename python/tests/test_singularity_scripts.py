"""Static and fake-command tests for EMU's Singularity scripts (Phase 2:
splitting emu.sif into a MITgcm image and a tools image).

The scripts are bash, not Python; these tests read them, run `bash -n`,
and run some of them with fake commands (git, make, genmake2, singularity)
on PATH, so nothing is cloned, compiled or run for real.
"""

import os
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SING = REPO / "emu" / "singularity"
COMPILE = SING / "emu_compile_mdl.sh"


def _bash_n(path):
    """`bash -n` (syntax check) of a script; returns the result."""
    return subprocess.run(["bash", "-n", str(path)], capture_output=True, text=True)


# ---- Task 1: emu_compile_mdl.sh pins the model source ----

@pytest.fixture
def fake_build(tmp_path):
    """A fake toolchain for emu_compile_mdl.sh: `git clone` makes the
    directories a MITgcm/ECCO-v4-Configurations clone would have, `git
    checkout` and `git rev-parse` are recorded, genmake2/make create the
    executables the script copies, and everything run is logged.
    """
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "calls.log"
    (bin_dir / "git").write_text(f"""#!/bin/bash
echo "git $*" >> {log}
case "$1" in
  clone)
    # the last argument (or the URL's basename) is the target directory
    url=""; for a in "$@"; do case "$a" in http*) url=$a ;; esac; done
    name=$(basename "$url" .git)
    if [ "$name" = MITgcm ]; then
        mkdir -p MITgcm/tools/build_options && touch MITgcm/tools/genmake2
        chmod +x MITgcm/tools/genmake2
    else
        d="$name/ECCOv4 Release 4/flux-forced"
        mkdir -p "$d/code" "$d/code_offline_ptracer" "$d/namelist" "$d/namelist_offline_ptracer" "$d/scripts"
        touch "$d/code_offline_ptracer/OFFLINE_OPTIONS.h.fwd" "$d/code_offline_ptracer/OFFLINE_OPTIONS.h.adj"
    fi ;;
  -C|checkout)
    # git [-C DIR] checkout [-q] COMMIT: fail for the made-up commit "missing0"
    case " $* " in *" missing0 "*) exit 1 ;; esac ;;
  rev-parse) echo "${{FAKE_REV:-f1815e0aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa}}" ;;
esac
exit 0
""")
    (bin_dir / "make").write_text(f"""#!/bin/bash
echo "make $* in $PWD" >> {log}
touch SIZE.h
case "$*" in
  all) touch mitgcmuv ;;
  adall) touch mitgcmuv_ad ;;
esac
""")
    for f in bin_dir.iterdir():
        f.chmod(0o755)
    # genmake2 comes from the fake MITgcm clone: an empty executable, a no-op
    return bin_dir, log


def _emu_tree(tmp_path, nprocs=(48,)):
    """A minimal EMU source tree: emu/singularity/<script> and the
    per-nproc SIZE.h the build links in.
    """
    root = tmp_path / "src"
    (root / "emu" / "singularity").mkdir(parents=True)
    script = root / "emu" / "singularity" / "emu_compile_mdl.sh"
    script.write_text(COMPILE.read_text())
    script.chmod(0o755)
    for n in nprocs:
        d = root / "emu" / "emu_input" / "nproc" / str(n)
        d.mkdir(parents=True)
        (d / "SIZE.h").write_text("c SIZE\n")
    return root, script


def _run_compile(tmp_path, fake_build, *args, nproc="48", env=None, cwd=None):
    bin_dir, log = fake_build
    root, script = _emu_tree(tmp_path)
    # The adjoint step copies ad_taf_output.f from a TAF directory
    taf = tmp_path / "opt_nproc" / nproc
    taf.mkdir(parents=True)
    (taf / "ad_taf_output.f").write_text("c fake TAF output\n")
    run_env = dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}",
                   EMU_TAF_DIR=str(tmp_path / "opt_nproc"))
    run_env.update(env or {})
    result = subprocess.run(["bash", str(script)] + list(args), input=nproc + "\n",
                            capture_output=True, text=True, env=run_env,
                            cwd=str(cwd or root))
    return root, result, log.read_text() if log.exists() else ""


def test_compile_script_syntax():
    assert _bash_n(COMPILE).returncode == 0


def test_config_is_pinned_by_default(tmp_path, fake_build):
    root, result, calls = _run_compile(tmp_path, fake_build)
    assert result.returncode == 0, result.stdout[-2000:] + result.stderr[-2000:]
    assert "git clone https://github.com/MITgcm/MITgcm.git -b checkpoint66g" in calls
    assert "checkout -q f1815e0" in calls
    # The commits used are written next to the executables
    info = (root / "emu" / "exe" / "nproc" / "48" / "BUILD_SOURCES").read_text()
    assert "MITgcm checkpoint66g" in info and "ECCO-v4-Configurations f1815e0" in info


def test_config_commit_can_be_chosen(tmp_path, fake_build):
    _, result, calls = _run_compile(tmp_path, fake_build,
                                    env={"EMU_CONFIG_COMMIT": "8089a8f"})
    assert result.returncode == 0
    assert "checkout -q 8089a8f" in calls and "f1815e0" not in calls


def test_missing_config_commit_stops(tmp_path, fake_build):
    _, result, _ = _run_compile(tmp_path, fake_build, env={"EMU_CONFIG_COMMIT": "missing0"})
    assert result.returncode != 0
    assert "missing0" in result.stdout + result.stderr


def test_default_layout_is_unchanged(tmp_path, fake_build):
    # Without options: builds in <emu_dir>/WORKDIR, writes <emu_dir>/emu/exe/nproc/<N>,
    # and copies namelist, namelist_offline_ptracer and scripts into emu_dir (step 6)
    root, result, calls = _run_compile(tmp_path, fake_build)
    assert result.returncode == 0
    exe = root / "emu" / "exe" / "nproc" / "48"
    for name in ("trc.x", "trc_ad.x", "v4r4_flx.x", "v4r4_flx_ad.x"):
        assert (exe / name).exists(), name
    assert (root / "WORKDIR").is_dir()
    for name in ("namelist", "namelist_offline_ptracer", "scripts"):
        assert (root / name).is_dir(), name


def test_image_build_options_relocate_everything(tmp_path, fake_build):
    # --src: EMU source (emu/emu_input/nproc/<N>/SIZE.h); --build: build tree;
    # --out: executables; --no-copy-input: skip step 6
    build, out = tmp_path / "build", tmp_path / "exe"
    root, result, calls = _run_compile(
        tmp_path, fake_build, "--src", str(tmp_path / "src"), "--build", str(build),
        "--out", str(out), "--no-copy-input", cwd=tmp_path)
    assert result.returncode == 0, result.stdout[-2000:] + result.stderr[-2000:]
    for name in ("trc.x", "trc_ad.x", "v4r4_flx.x", "v4r4_flx_ad.x"):
        assert (out / "48" / name).exists(), name
    assert (build / "MITgcm").is_dir()
    assert not (root / "WORKDIR").exists() and not (root / "emu" / "exe").exists()
    for name in ("namelist", "namelist_offline_ptracer", "scripts"):
        assert not (root / name).exists(), name
    # The TAF output went into the build tree only
    tafs = [p for p in tmp_path.rglob("ad_taf_output.f") if "opt_nproc" not in str(p)]
    assert tafs and all(str(p).startswith(str(build)) for p in tafs)


def test_unknown_option_stops(tmp_path, fake_build):
    _, result, _ = _run_compile(tmp_path, fake_build, "--bogus")
    assert result.returncode != 0 and "--bogus" in result.stdout + result.stderr
