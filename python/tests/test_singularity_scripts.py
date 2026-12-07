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


# ---- Task 2: image definitions ----

TOOLS_DEF = SING / "sif_tools.def"
MITGCM_DEF = SING / "sif_mitgcm.def"


def _sections(path):
    """{section name: text} of a Singularity .def file (%post, %files, ...);
    the header (before the first %section) is under "header".
    """
    sections, name, lines = {}, "header", []
    for line in path.read_text().splitlines():
        if line.startswith("%"):
            sections[name] = "\n".join(lines)
            name, lines = line.split()[0][1:], []
        else:
            lines.append(line)
    sections[name] = "\n".join(lines)
    return sections


@pytest.mark.parametrize("path", [TOOLS_DEF, MITGCM_DEF])
def test_def_takes_source_from_the_archive_not_main(path):
    # The source is the archive of the tested commit (a build argument),
    # never a fresh clone of ECCO-EIS main as sif.def does
    s = _sections(path)
    assert "{{ emu_src }}" in s["files"]
    assert "github.com/ECCO-GROUP/ECCO-EIS" not in path.read_text()


@pytest.mark.parametrize("path, image", [(TOOLS_DEF, "tools"), (MITGCM_DEF, "mitgcm")])
def test_def_environment_and_labels(path, image):
    s = _sections(path)
    env = s["environment"]
    assert "export emu_dir=/ecco" in env and "export emu_exe=/ecco/exe" in env
    assert "export emu_input_dir=/emu_input_dir" in env
    labels = s["labels"]
    assert f"org.ecco.emu.image {image}" in labels
    assert "org.ecco.emu.release v4r4-llc90-flux" in labels
    assert "org.ecco.emu.version {{ emu_version }}" in labels
    # The mount points the scripts bind to, including the host EMU directory
    for mount in ("/ecco/emu", "/emu_input_dir", "/inside_out", "/inside_alt"):
        assert f"mkdir -p {mount}" in s["post"] or mount in s["post"]


def test_tools_def_packages_and_contents():
    post = _sections(TOOLS_DEF)["post"]
    for package in ("gfortran", "make", "python3", "parallel", "locales"):
        assert package in post, package
    assert "make all" in post
    # Only the programs are kept: the source tree is deleted afterwards
    assert "rm -rf /opt/emu_src" in post
    # No MPI in the tools image
    for word in ("OMPI_", "openmpi", "mpif77", "mpiexec"):
        assert word not in post, word


def test_mitgcm_def_builds_outside_ecco_and_removes_taf_output():
    s = _sections(MITGCM_DEF)
    post, files = s["post"], s["files"]
    assert "{{ nproc_tar }}" in files
    assert "python3" in post and "OMPI_VERSION=4.1.5" in post  # same OpenMPI as emu.sif
    # Every nproc, built in /opt/build into /ecco/exe/nproc, nothing copied into the source
    assert "for nproc in 13 36 48 68 72 96 192 360" in post
    assert "--src /opt/emu_src --build /opt/build --out /ecco/exe/nproc --no-copy-input" in post
    assert "EMU_TAF_DIR=/opt/nproc" in post
    # The TAF output, the build tree and the source are removed in %post
    for path in ("/opt/nproc.tar", "/opt/nproc", "/opt/build", "/opt/emu_src"):
        assert f"rm -rf {path}" in post, path
    removal = post.index("rm -rf /opt/nproc")
    assert post.index("--src /opt/emu_src") < removal
    # No analysis programs: no `make all` of EMU's Makefile
    assert "make all" not in post
    assert "org.ecco.emu.config {{ config_commit }}" in s["labels"]
    assert "org.ecco.emu.taf_md5 {{ taf_md5 }}" in s["labels"]


def test_mitgcm_def_never_puts_taf_output_under_ecco():
    post = _sections(MITGCM_DEF)["post"]
    for line in post.splitlines():
        if "ad_taf_output" in line or "nproc.tar" in line:
            assert "/ecco" not in line, line


@pytest.mark.parametrize("path", [TOOLS_DEF, MITGCM_DEF])
def test_def_base_image_comes_from_docker_hub(path):
    # penguin can't reach the Sylabs library (library://, used by sif.def);
    # the same Ubuntu 22.04 comes from Docker Hub
    header = _sections(path)["header"]
    assert "Bootstrap: docker" in header and "From: ubuntu:22.04" in header


# ---- Task 3: build wrapper and image checks ----

BUILD = SING / "build_images.sh"

CHECK = SING / "check_images.sh"


def _git(repo, *args):
    subprocess.run(["git", "-C", str(repo)] + list(args), check=True, capture_output=True,
                   env=dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@x",
                            GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@x"))


@pytest.fixture
def mini_repo(tmp_path):
    """A small git repo laid out like ECCO-EIS, holding the real
    build_images.sh and .def files, committed and tagged.
    """
    repo = tmp_path / "ECCO-EIS"
    sing = repo / "emu" / "singularity"
    sing.mkdir(parents=True)
    for f in (BUILD, TOOLS_DEF, MITGCM_DEF):
        (sing / f.name).write_text(f.read_text())
    (sing / BUILD.name).chmod(0o755)
    (repo / "README.md").write_text("x\n")
    _git(repo, "init", "-q")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "x")
    _git(repo, "tag", "v0.0-test")
    return repo


@pytest.fixture
def fake_singularity(tmp_path, local_scratch):
    """A fake `singularity build` that records its arguments and the
    scratch environment, writes a log with a TAF source line among
    ordinary ones, and fails when FAKE_BUILD_FAIL is set.
    """
    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir()
    record = tmp_path / "singularity_args"
    script = """#!/bin/bash
echo "$@" > RECORD
echo "TMPDIR=$SINGULARITY_TMPDIR CACHEDIR=$SINGULARITY_CACHEDIR" >> RECORD
mkdir -p "$SINGULARITY_TMPDIR/build-temp-1/rootfs/opt/nproc"
# A gfortran warning about TAF output, in gfortran's real layout
echo "+ make adall"
echo "ad_taf_output.f:1234:72:"
echo ""
echo " 1234 |       adfoo = adbar * 2.0d0"
echo "      |                                                                        1"
echo "Warning: Unused variable 'adfoo' declared at (1) [-Wunused-variable]"
echo "INFO:    Build complete"
[ -n "$FAKE_BUILD_FAIL" ] && exit 1
# `singularity build [options] IMAGE DEF`: the image is the next-to-last argument
args=("$@")
echo sif > "${args[$#-2]}"
"""
    (bin_dir / "singularity").write_text(script.replace("RECORD", str(record)))
    (bin_dir / "singularity").chmod(0o755)
    return bin_dir, record, local_scratch


@pytest.fixture
def local_scratch():
    """A scratch root on local disk: build_images.sh refuses NFS, and the
    test temp directory may be on NFS (emu_test puts it on the shared disk).
    """
    import shutil
    import tempfile
    path = Path(tempfile.mkdtemp(prefix="emu_build_test.", dir="/var/tmp"))
    yield path
    shutil.rmtree(path, ignore_errors=True)


def _run_build(repo, fake_singularity, tmp_path, *args, env=None):
    bin_dir, record, scratch_root = fake_singularity
    run_env = dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}",
                   EMU_BUILD_SCRATCH=str(scratch_root))
    run_env.update(env or {})
    result = subprocess.run(["bash", str(repo / "emu" / "singularity" / BUILD.name)] + list(args),
                            capture_output=True, text=True, env=run_env, cwd=str(repo))
    return result, scratch_root, record


def test_build_script_syntax():
    assert _bash_n(BUILD).returncode == 0 and _bash_n(CHECK).returncode == 0


def test_build_tools_image(mini_repo, fake_singularity, tmp_path):
    out = tmp_path / "out"
    result, scratch, record = _run_build(mini_repo, fake_singularity, tmp_path,
                                         "tools", "--out", str(out))
    assert result.returncode == 0, result.stdout + result.stderr
    args = record.read_text()
    assert "build --fakeroot" in args and "sif_tools.def" in args
    assert "--build-arg emu_version=v0.0-test" in args
    assert "--build-arg emu_src=" in args and "nproc_tar" not in args
    assert f"TMPDIR={scratch}/" in args
    (image,) = out.glob("emu-tools-v0.0-test.sif")
    assert list(scratch.iterdir()) == []  # scratch removed


def test_build_mitgcm_image_reads_nproc_tar(mini_repo, fake_singularity, tmp_path):
    out = tmp_path / "out"
    taf = tmp_path / "nproc.tar"
    taf.write_bytes(b"fake taf output")
    result, scratch, record = _run_build(mini_repo, fake_singularity, tmp_path, "mitgcm",
                                         "--out", str(out), "--nproc-tar", str(taf))
    assert result.returncode == 0, result.stdout + result.stderr
    args = record.read_text()
    assert f"--build-arg nproc_tar={taf}" in args and "sif_mitgcm.def" in args
    assert "--build-arg config_commit=f1815e0" in args
    import hashlib
    assert f"--build-arg taf_md5={hashlib.md5(b'fake taf output').hexdigest()}" in args
    assert (out / "emu-mitgcm-v4r4-v0.0-test.sif").exists()
    # nproc.tar was only read: no copy of it anywhere in the output or scratch
    assert not list(out.rglob("nproc*")) and list(scratch.iterdir()) == []


def test_mitgcm_needs_nproc_tar(mini_repo, fake_singularity, tmp_path):
    result, _, _ = _run_build(mini_repo, fake_singularity, tmp_path, "mitgcm",
                              "--out", str(tmp_path / "out"))
    assert result.returncode == 2 and "--nproc-tar" in result.stderr


def test_kept_log_has_no_taf_source(mini_repo, fake_singularity, tmp_path):
    out = tmp_path / "out"
    result, _, _ = _run_build(mini_repo, fake_singularity, tmp_path, "tools", "--out", str(out))
    assert result.returncode == 0
    (log,) = out.glob("build_tools_*.log")
    text = log.read_text()
    assert "Build complete" in text and "make adall" in text
    assert "ad_taf_output.f:" not in text and "adfoo" not in text
    assert "5 lines from TAF output removed" in text


def test_failed_build_still_removes_scratch(mini_repo, fake_singularity, tmp_path):
    out = tmp_path / "out"
    result, scratch, _ = _run_build(mini_repo, fake_singularity, tmp_path, "tools",
                                    "--out", str(out), env={"FAKE_BUILD_FAIL": "1"})
    assert result.returncode != 0
    assert list(scratch.iterdir()) == []  # the rootfs with /opt/nproc is gone
    assert not list(out.glob("*.sif"))
    # The (filtered) log is kept for diagnosis
    (log,) = out.glob("build_tools_*.log")
    assert "adfoo" not in log.read_text()


def test_dirty_tree_is_refused(mini_repo, fake_singularity, tmp_path):
    (mini_repo / "README.md").write_text("edited\n")
    result, _, record = _run_build(mini_repo, fake_singularity, tmp_path, "tools",
                                   "--out", str(tmp_path / "out"))
    assert result.returncode == 2 and "uncommitted" in result.stderr
    assert not record.exists()


def test_existing_image_is_not_overwritten(mini_repo, fake_singularity, tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    (out / "emu-tools-v0.0-test.sif").write_text("old")
    result, _, record = _run_build(mini_repo, fake_singularity, tmp_path, "tools",
                                   "--out", str(out))
    assert result.returncode == 2 and "exists" in result.stderr
    assert (out / "emu-tools-v0.0-test.sif").read_text() == "old" and not record.exists()


def test_scratch_must_be_local(mini_repo, fake_singularity, tmp_path):
    # fakeroot builds fail on NFS ("could not open rootfs"): scratch on an
    # nfs mount is refused before building
    result, _, record = _run_build(mini_repo, fake_singularity, tmp_path, "tools",
                                   "--out", str(tmp_path / "out"),
                                   env={"EMU_BUILD_SCRATCH": "/net/b230-304-t3/ecco_nfs_1"})
    assert result.returncode == 2 and "local disk" in result.stderr
    assert not record.exists()


def test_def_files_are_not_touched_by_a_build(mini_repo, fake_singularity, tmp_path):
    before = (mini_repo / "emu" / "singularity" / "sif_tools.def").read_text()
    _run_build(mini_repo, fake_singularity, tmp_path, "tools", "--out", str(tmp_path / "out"))
    assert (mini_repo / "emu" / "singularity" / "sif_tools.def").read_text() == before


# ---- check_images.sh (run against fake images: a directory tree + a fake singularity) ----

TOOLS_X = ("samp.x do_samp.x fgrd_spec.x fgrd_pert.x fgrd.x adj.x conv.x do_conv.x trc.x "
           "budg.x do_budg.x do_budg_flx_combine.x msim_ave6hrly.x msim_avefiles.x msim_ic.x "
           "set_samp.x do_atrb.x mask.x check_timing.x").split()
NPROCS = (13, 36, 48, 68, 72, 96, 192, 360)
MITGCM_X = ("v4r4_flx.x", "v4r4_flx_ad.x", "trc.x", "trc_ad.x")


@pytest.fixture
def fake_image(tmp_path):
    """make(kind, **breakage) builds a directory standing in for an
    image's root filesystem, and a fake `singularity` whose `exec IMG
    sh -c CMD` runs CMD with / mapped to that directory (by prefixing
    paths) and whose `inspect --labels` prints the labels.
    """
    bin_dir = tmp_path / "fakebin_check"
    bin_dir.mkdir()

    def make(kind, labels=None, missing=(), extra=(), unresolved=False, no_python=False,
             emu_not_empty=False):
        root = tmp_path / f"root_{kind}"
        if kind == "tools":
            names = [f"ecco/exe/{x}" for x in TOOLS_X]
        else:
            names = [f"ecco/exe/nproc/{n}/{x}" for n in NPROCS for x in MITGCM_X] + ["opt/hello.x"]
        for name in names + list(extra):
            if name in missing:
                continue
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text("binary")
        (root / "ecco" / "emu").mkdir(parents=True, exist_ok=True)
        if emu_not_empty:
            (root / "ecco" / "emu" / "leftover").write_text("x")
        for mount in ("emu_input_dir", "inside_out", "inside_alt"):
            (root / mount).mkdir(exist_ok=True)
        labels = labels or {"org.ecco.emu.image": kind, "org.ecco.emu.release": "v4r4-llc90-flux",
                            "org.ecco.emu.version": "v0.0-test"}
        if kind == "mitgcm" and "org.ecco.emu.config" not in labels:
            labels["org.ecco.emu.config"] = "f1815e0"
        image = tmp_path / f"{kind}.sif"
        image.write_text("\n".join(f"{k}: {v}" for k, v in labels.items()) + "\n")
        (tmp_path / f"{kind}.root").write_text(str(root))
        (tmp_path / f"{kind}.flags").write_text(
            ("unresolved\n" if unresolved else "") + ("no_python\n" if no_python else ""))
        return image
    script = """#!/bin/bash
# fake singularity for check_images.sh tests: `inspect --labels IMG`
# prints the labels; `exec IMG sh -c CMD` runs CMD against the fake root,
# with absolute paths moved under it, ldd and command -v emulated
cmd=$1; shift
if [ "$cmd" = inspect ]; then
    for a in "$@"; do img=$a; done; cat "$img"; exit 0
fi
img=$1                   # exec IMG sh -c CMD
root=$(cat "${img%.sif}.root"); flags=$(cat "${img%.sif}.flags")
cmd=$4
case "$cmd" in
  "ldd "*)
    case "$flags" in *unresolved*) echo "libgfortran.so.5 => not found" ;; esac; exit 0 ;;
  "command -v "*)
    c=${cmd#command -v }; c=${c%% *}
    case "$c:$flags" in python3:*no_python*) exit 1 ;; esac; exit 0 ;;
esac
# Other commands (test -f, find, ls): paths under the fake root
cmd=$(sed -E -e "s#(^| )/#\\1$root/#g" <<< "$cmd")
# (the command's exit status, not sed's, is the result)
set -o pipefail
bash -c "$cmd" | sed -e "s#^$root##"
"""
    (bin_dir / "singularity").write_text(script)
    (bin_dir / "singularity").chmod(0o755)
    return make, bin_dir


def _check(bin_dir, *args):
    env = dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}")
    return subprocess.run(["bash", str(CHECK)] + [str(a) for a in args],
                          capture_output=True, text=True, env=env)


def test_check_good_images(fake_image):
    make, bin_dir = fake_image
    for kind in ("tools", "mitgcm"):
        result = _check(bin_dir, kind, make(kind))
        assert result.returncode == 0, result.stdout + result.stderr
        assert "All checks passed" in result.stdout


@pytest.mark.parametrize("kind, breakage, message", [
    ("tools", {"missing": ("ecco/exe/samp.x",)}, "missing: /ecco/exe/samp.x"),
    ("mitgcm", {"missing": ("ecco/exe/nproc/360/v4r4_flx_ad.x",)},
     "missing: /ecco/exe/nproc/360/v4r4_flx_ad.x"),
    ("mitgcm", {"extra": ("opt/nproc/48/ad_taf_output.f",)}, "TAF output in the image"),
    ("mitgcm", {"extra": ("opt/nproc.tar",)}, "TAF output in the image"),
    ("tools", {"extra": ("ecco/exe/nproc/48/ad_input_code.f",)}, "TAF output in the image"),
    ("tools", {"emu_not_empty": True}, "/ecco/emu is not empty"),
    ("tools", {"unresolved": True}, "library not found"),
    ("mitgcm", {"no_python": True}, "command not found in the image: python3"),
    ("tools", {"labels": {"org.ecco.emu.image": "mitgcm"}}, "label org.ecco.emu.image"),
    ("mitgcm", {"labels": {"org.ecco.emu.image": "mitgcm", "org.ecco.emu.release": "x",
                           "org.ecco.emu.version": "v", "org.ecco.emu.config": "abc"}},
     "label org.ecco.emu.config"),
])
def test_check_finds_problems(fake_image, kind, breakage, message):
    make, bin_dir = fake_image
    result = _check(bin_dir, kind, make(kind, **breakage))
    assert result.returncode == 1, result.stdout
    assert message in result.stdout


def test_check_usage(fake_image):
    make, bin_dir = fake_image
    assert _check(bin_dir, "bogus", make("tools")).returncode == 2
    assert _check(bin_dir, "tools", "/no/such.sif").returncode == 2


# ---- Task 6: scripts use two image settings ----

# Every `singularity exec` in emu/singularity/*.sh, in order within each
# script, with the image it must use: "mitgcm" when it runs or sets up
# MITgcm (exe/nproc/, v4r4_flx, FRW_OR_ADJ, MPI runs, hello.x), "tools"
# otherwise. Not covered (stated): sif_create.sh and sif_ad_* (the old
# emu.sif build), check_images.sh and build_images.sh (image tools),
# emu/emu_setup.sh (stays on emu.sif), emu/install_access.sh (legacy).
EXEC_TABLE = {
    "emu_adj.sh": ["tools", "tools", "tools"],
    "emu_atrb.sh": ["tools", "tools"],
    "emu_budg.sh": ["tools", "tools"],
    "emu_conv.sh": ["tools"],
    "emu_env.sh": ["mitgcm", "tools", "tools"],
    "emu_fgrd.sh": ["tools", "tools", "tools"],
    "emu_hello.sh": ["mitgcm"],
    "emu_msim.sh": ["tools", "tools"],
    "emu_samp.sh": ["tools", "tools", "tools"],
    "emu_trc.sh": ["tools", "tools", "tools"],
    "misc_mask.sh": ["tools"],
    "misc_msim_data.sh": ["tools"],
    "misc_msim_diagnostics.sh": ["tools"],
    "misc_msim_forcing.sh": ["tools"],
    "misc_msim_ic.sh": ["tools", "tools", "tools", "tools"],
    "misc_msim_pickup.sh": ["tools"],
    "pbs_adj.sh": ["mitgcm", "mitgcm"],
    "pbs_budg.sh": ["tools", "tools"],
    "pbs_conv.sh": ["tools"],
    "pbs_fgrd.sh": ["mitgcm", "tools"],
    "pbs_msim.sh": ["mitgcm"],
    "pbs_trc.sh": ["mitgcm", "mitgcm", "tools"],
}
NOT_COVERED = {"sif_create.sh", "check_images.sh", "build_images.sh", "emu_compile_mdl.sh",
               "emu_compile_mdl_wo_ad.sh"}
# Scripts run inside a container (not themselves calling singularity)
IN_CONTAINER = ["do_adj_prep.sh", "do_fgrd_pert.sh", "do_trc_prep.sh", "setup_forcing.sh"]
SHARED_SETUP = [REPO / "emu" / f"setup_{t}.sh" for t in ("adj", "budg", "conv", "samp", "trc")]


def _code_lines(path):
    """(number, text) of a script's non-comment lines, with backslash
    continuations joined onto the first line.
    """
    out, pending, start = [], "", 0
    for number, line in enumerate(path.read_text().splitlines(), 1):
        if not pending and line.strip().startswith("#"):
            continue
        if not pending:
            start = number
        pending += line.rstrip("\\") + " " if line.endswith("\\") else line
        if not line.endswith("\\"):
            out.append((start, pending))
            pending = ""
    return out


def _execs(path):
    """(line number, text) of each `singularity exec` command in a script."""
    return [(n, t) for n, t in _code_lines(path) if "singularity exec" in t]


def test_exec_table_covers_every_script():
    found = {p.name for p in SING.glob("*.sh") if _execs(p)} - NOT_COVERED
    found = {f for f in found if not f.startswith("sif_")}
    assert found == set(EXEC_TABLE), (found ^ set(EXEC_TABLE))


# emu_env.sh's settings logic changes in Task 7 (its execs too)
TASK7 = {"emu_env.sh"}


@pytest.mark.parametrize("script", sorted(EXEC_TABLE))
def test_each_exec_uses_the_right_image_and_the_bind(script):
    if script in TASK7:
        pytest.xfail("emu_env.sh is changed in Task 7")
    execs = _execs(SING / script)
    assert len(execs) == len(EXEC_TABLE[script]), [n for n, _ in execs]
    for (number, text), kind in zip(execs, EXEC_TABLE[script]):
        assert f"${{{kind}_image}}" in text, f"{script}:{number} should use {kind}_image"
        other = "tools" if kind == "mitgcm" else "mitgcm"
        assert f"{other}_image" not in text, f"{script}:{number}"
        assert "${emu_bind}" in text, f"{script}:{number} lacks ${{emu_bind}}"


@pytest.mark.parametrize("script", sorted(EXEC_TABLE))
def test_no_single_image_setting_left(script):
    text = (SING / script).read_text()
    assert "singularity_image" not in text and "SINGULARITY_IMAGE" not in text.replace(
        "MITGCM_IMAGE", "").replace("TOOLS_IMAGE", "") or script == "emu_env.sh"


@pytest.mark.parametrize("script", sorted(set(EXEC_TABLE) - {"emu_env.sh"}))
def test_settings_come_from_placeholders(script):
    # Each script names both images and the bind through install-time placeholders
    text = (SING / script).read_text()
    kinds = set(EXEC_TABLE[script])
    for kind in kinds:
        placeholder = "MITGCM_IMAGE" if kind == "mitgcm" else "TOOLS_IMAGE"
        assert f"{kind}_image={placeholder}" in text, script
    assert 'emu_bind="EMU_BIND"' in text, script


def test_new_placeholders_dont_contain_old_ones():
    # emu_env.sh replaces placeholders with plain sed: a new name holding an
    # old one (e.g. HOST_EMU_DIR -> HOST_/ecco) would be corrupted
    old = ["PUBLICDIR", "EMU_DIR", "SINGULARITY_IMAGE", "EMU_INPUT_DIR", "NATIVE_MPIEXEC",
           "BATCH_COMMAND", "EMU_NPROC", "CHOOSE_NODES", "BASE_DIR"]
    for new in ("MITGCM_IMAGE", "TOOLS_IMAGE", "EMU_BIND"):
        assert not any(o in new for o in old), new


@pytest.mark.parametrize("path", sorted(SING.glob("*.sh")) + SHARED_SETUP,
                         ids=lambda p: p.name)
def test_program_paths_have_a_default(path):
    # Inside the new images programs are under /ecco/exe (emu_exe); emu.sif
    # and native installs don't set emu_exe, so every path falls back to
    # ${emu_dir}/emu/exe. Only the build scripts write there.
    if path.name in NOT_COVERED or path.name.startswith("sif_"):
        return
    if path.name in TASK7:
        pytest.xfail("emu_env.sh is changed in Task 7")
    for number, line in _code_lines(path):
        bare = line.replace("${emu_exe:-${emu_dir}/emu/exe}", "").replace(
            "\\${emu_exe:-\\${emu_dir}/emu/exe}", "")
        assert "emu/exe" not in bare, f"{path.name}:{number}: {line.strip()}"


@pytest.mark.parametrize("path", [SING / s for s in sorted(EXEC_TABLE)]
                         + [SING / s for s in IN_CONTAINER] + SHARED_SETUP,
                         ids=lambda p: p.name)
def test_changed_scripts_pass_bash_n(path):
    result = _bash_n(path)
    assert result.returncode == 0, result.stderr


def test_shared_setup_scripts_still_work_on_the_host(tmp_path):
    # Native installs run emu/setup_*.sh on the host with only emu_dir set:
    # they must copy from ${emu_dir}/emu/exe as before
    emu_dir = tmp_path / "emu_dir"
    exe = emu_dir / "emu" / "exe"
    exe.mkdir(parents=True)
    for name in ("adj.x", "budg.x", "conv.x", "samp.x", "trc.x"):
        (exe / name).write_text(name)
    for name in ("data_emu_niter0", "data.ecco_adj", "data_trc", "pickup_ptracer.meta"):
        (emu_dir / "emu" / name).write_text(name)
    for script in SHARED_SETUP:
        run = tmp_path / f"run_{script.stem}"
        run.mkdir()
        env = {k: v for k, v in os.environ.items() if k != "emu_exe"}
        env["emu_dir"] = str(emu_dir)
        result = subprocess.run(["bash", str(script)], cwd=run, env=env,
                                capture_output=True, text=True)
        assert result.returncode == 0, (script.name, result.stderr)
        tool = script.stem.split("_")[1]
        assert (run / f"{tool}.x").exists(), script.name
        assert (run / f"{tool}.x").read_text() == f"{tool}.x"


def test_shared_setup_scripts_use_emu_exe_in_the_new_images(tmp_path):
    exe = tmp_path / "ecco_exe"
    exe.mkdir()
    (exe / "samp.x").write_text("new image")
    emu_dir = tmp_path / "emu_dir"
    (emu_dir / "emu").mkdir(parents=True)
    (emu_dir / "emu" / "data.ecco_adj").write_text("x")
    run = tmp_path / "run"
    run.mkdir()
    env = dict(os.environ, emu_dir=str(emu_dir), emu_exe=str(exe))
    result = subprocess.run(["bash", str(REPO / "emu" / "setup_samp.sh")], cwd=run, env=env,
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert (run / "samp.x").read_text() == "new image"
