"""Fake-command tests for EMU's native emu_compile_mdl.sh: it pins the
ECCO-v4-Configurations commit, as the Singularity one does.

The script is run with fake git, make and staf on PATH (the fake_build
fixture of test_singularity_scripts.py), and with the NAS-only module
setup (/usr/local/lib/global.profile, set_modules.sh) replaced by empty
files, so nothing is cloned, compiled or loaded for real.
"""

import os
import subprocess
from pathlib import Path

from test_singularity_scripts import fake_build  # noqa: F401 (a fixture)

REPO = Path(__file__).resolve().parents[2]
COMPILE = REPO / "emu" / "native" / "emu_compile_mdl.sh"
NAS_PROFILE = "/usr/local/lib/global.profile"


def test_native_compile_script_syntax():
    assert subprocess.run(["bash", "-n", str(COMPILE)]).returncode == 0


def _run_native(tmp_path, fake_build, env=None):  # noqa: F811
    """Run a copy of the native script in a minimal EMU tree; returns
    (tree root, result, the fake commands' log).
    """
    bin_dir, log = fake_build
    # The tree: emu/native/<script>, an empty set_modules.sh, and SIZE.h for nproc 48
    root = tmp_path / "src"
    native = root / "emu" / "native"
    native.mkdir(parents=True)
    (native / "set_modules.sh").write_text("")
    (root / "emu" / "emu_input" / "nproc" / "48").mkdir(parents=True)
    (root / "emu" / "emu_input" / "nproc" / "48" / "SIZE.h").write_text("c SIZE\n")
    # The script, its NAS profile pointed at an empty file
    profile = tmp_path / "global.profile"
    profile.write_text("")
    text = COMPILE.read_text()
    assert NAS_PROFILE in text
    script = native / "emu_compile_mdl.sh"
    script.write_text(text.replace(NAS_PROFILE, str(profile)))
    script.chmod(0o755)
    # A fake staf, so the adjoint step runs (with the fake make)
    (bin_dir / "staf").write_text("#!/bin/bash\nexit 0\n")
    (bin_dir / "staf").chmod(0o755)
    # Run it with nproc 48 on stdin
    run_env = dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}")
    run_env.pop("EMU_CONFIG_COMMIT", None)
    run_env.update(env or {})
    result = subprocess.run(["bash", str(script)], input="48\n", capture_output=True,
                            text=True, env=run_env, cwd=str(root))
    return root, result, log.read_text() if log.exists() else ""


def test_native_config_is_pinned_by_default(tmp_path, fake_build):  # noqa: F811
    root, result, calls = _run_native(tmp_path, fake_build)
    assert result.returncode == 0, result.stdout[-2000:] + result.stderr[-2000:]
    assert "git clone https://github.com/MITgcm/MITgcm.git -b checkpoint66g" in calls
    assert "checkout -q f1815e0" in calls
    # The commits used are written next to the executables
    info = (root / "emu" / "exe" / "nproc" / "48" / "BUILD_SOURCES").read_text()
    assert "MITgcm checkpoint66g" in info and "ECCO-v4-Configurations f1815e0" in info
    # The executables are still made, in the same places
    for name in ("trc.x", "trc_ad.x", "v4r4_flx.x", "v4r4_flx_ad.x"):
        assert (root / "emu" / "exe" / "nproc" / "48" / name).exists()


def test_native_config_commit_can_be_chosen(tmp_path, fake_build):  # noqa: F811
    _, result, calls = _run_native(tmp_path, fake_build, env={"EMU_CONFIG_COMMIT": "8089a8f"})
    assert result.returncode == 0
    assert "checkout -q 8089a8f" in calls and "f1815e0" not in calls


def test_native_missing_config_commit_stops(tmp_path, fake_build):  # noqa: F811
    root, result, calls = _run_native(tmp_path, fake_build, env={"EMU_CONFIG_COMMIT": "missing0"})
    assert result.returncode != 0
    assert "missing0" in result.stdout + result.stderr
    # Nothing is compiled
    assert "make all" not in calls
