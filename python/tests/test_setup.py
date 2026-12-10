"""Tests for `emu setup` with options (emu.setup.install), installing
from a small temporary git repo (the source_repo fixture) so the
installed code is the code under test.
"""

import hashlib
import json
import os
import stat
import subprocess
import sys

import pytest

from emu import cli
from emu.setup import checks, guided, install
from emu.setup.install import SetupError

PYTHON = sys.executable


def _setup(source, prefix, inputs_root, *extra):
    """Run `emu setup --yes` with the given options; return the exit code."""
    return cli.main(["setup", "--yes", "--source", str(source), "--prefix", str(prefix),
                     "--inputs-root", str(inputs_root), "--python", PYTHON] + list(extra))


def _clean_env(**extra):
    """A minimal environment, as another user's login shell would give."""
    env = {"PATH": "/usr/bin:/bin", "LANG": "C"}
    env.update(extra)
    return env


def _run_emu(prefix, *args, cwd=None, env=None):
    return subprocess.run([str(prefix / "bin" / "emu")] + list(args), capture_output=True,
                          text=True, cwd=cwd, env=env or _clean_env())


def _records(prefix):
    return [line.split("\t") for line in (prefix / "install_record.txt").read_text().splitlines()]


@pytest.fixture
def paths(tmp_path):
    return tmp_path / "emu", tmp_path / "inputs"


# ---- fresh install ----

def test_fresh_install_layout(source_repo, paths, capsys):
    prefix, inputs_root = paths
    assert _setup(source_repo, prefix, inputs_root, "--batch", "none") == 0
    assert (prefix / "bin" / "emu").is_file()
    assert os.access(prefix / "bin" / "emu", os.X_OK)
    assert (prefix / "ECCO-EIS" / "python" / "emu" / "cli.py").is_file()
    assert (prefix / "ECCO-EIS" / "VERSION").read_text().strip() == "v0.0-test"
    # Precompiled, so other users never need to write __pycache__
    assert list((prefix / "ECCO-EIS" / "python" / "emu").glob("__pycache__/cli.*.pyc"))
    site = json.loads((prefix / "site.json").read_text())
    assert site["inputs_root"] == str(inputs_root) and site["python"] == PYTHON
    assert site["batch"] == {"system": "none"}
    (record,) = _records(prefix)
    assert record[1] == "install" and "version=v0.0-test" in record
    assert f"prefix={prefix}" in record and f"source={source_repo}" in record
    assert "release=v4r4-llc90-flux" in record
    out = capsys.readouterr().out
    assert f"export PATH={prefix}/bin:$PATH" in out or f"{prefix}/bin" in out


def test_install_is_readable_by_all(source_repo, paths):
    prefix, inputs_root = paths
    old = os.umask(0o077)
    try:
        assert _setup(source_repo, prefix, inputs_root, "--batch", "none") == 0
    finally:
        os.umask(old)
    for path in [prefix, *prefix.rglob("*")]:
        mode = path.stat().st_mode
        assert mode & stat.S_IROTH, path
        if path.is_dir() or os.access(path, os.X_OK):
            assert mode & stat.S_IXOTH, path
    assert inputs_root.stat().st_mode & 0o005 == 0o005


def test_pbs_site_settings(source_repo, paths):
    prefix, inputs_root = paths
    assert _setup(source_repo, prefix, inputs_root, "--batch", "pbs",
                  "--pbs-directive", "-l select=1:ncpus=40:model=cas_ait",
                  "--pbs-directive", "-q long", "--walltime", "24:00:00",
                  "--front-end", "pfe") == 0
    assert json.loads((prefix / "site.json").read_text())["batch"] == {
        "system": "pbs", "directives": ["-l select=1:ncpus=40:model=cas_ait", "-q long"],
        "walltime": "24:00:00", "front_end": "pfe"}


def test_installed_emu_runs_with_a_clean_environment(source_repo, paths, tmp_path):
    prefix, inputs_root = paths
    assert _setup(source_repo, prefix, inputs_root, "--batch", "none") == 0
    # From a directory holding an emu/ folder (as the ECCO-EIS root does)
    # and with an `emu` package in the user's site-packages: neither may
    # shadow the installed package
    decoy = tmp_path / "decoy"
    (decoy / "emu").mkdir(parents=True)
    (decoy / "emu" / "__init__.py").write_text("raise SystemExit('wrong emu')\n")
    user_base = tmp_path / "userbase"
    site_dir = user_base / "lib" / f"python{sys.version_info[0]}.{sys.version_info[1]}" / \
        "site-packages" / "emu"
    site_dir.mkdir(parents=True)
    (site_dir / "__init__.py").write_text("raise SystemExit('wrong emu')\n")
    result = _run_emu(prefix, "--version", cwd=decoy,
                      env=_clean_env(PYTHONUSERBASE=str(user_base), PYTHONPATH=str(decoy)))
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == f"emu 0.1.0 (EMU v0.0-test, installed in {prefix})"


def test_installed_fetch_uses_the_install(source_repo, paths, drive_server, tmp_path):
    # The installed bin/emu (a subprocess) downloads from the fake server
    # through a test release written into the installed copy, with HOME
    # an empty read-only directory, and reads the inventory from the
    # install, not from the checkout it was installed from
    prefix, inputs_root = paths
    assert _setup(source_repo, prefix, inputs_root, "--batch", "none") == 0
    content = b"abc"
    drive_server.add_file("remote/emu_ref/a.data", content)
    releases = prefix / "ECCO-EIS" / "python" / "emu" / "releases" / "test-release"
    releases.mkdir()
    releases.chmod(0o755)
    (releases / "release.json").write_text(json.dumps({
        "name": "test-release", "base_url": drive_server.base_url,
        "inventory_path": "emu/misc_build_inventory.emu_input_dir.txt",
        "path_map": {"emu_ref": "remote/emu_ref"}, "always_group": [],
        "tool_groups": {"samp": ["emu_ref"]}}))
    (source_repo / "emu" / "misc_build_inventory.emu_input_dir.txt").write_text("garbage\n")
    home = tmp_path / "home"
    home.mkdir(mode=0o555)
    env = _clean_env(HOME=str(home), EMU_EARTHDATA_USER=drive_server.username,
                     EMU_WEBDAV_PASSWORD=drive_server.password)
    target = inputs_root / "test-release"
    result = _run_emu(prefix, "inputs", "fetch", "--release", "test-release",
                      "--dir", str(target), "--all", env=env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert (target / "emu_ref" / "a.data").read_bytes() == content
    assert hashlib.md5(content).hexdigest() == "900150983cd24fb0d6963f7d28e17f72"
    assert list(home.iterdir()) == []


# ---- update ----

def test_update_keeps_site_settings_and_appends_a_record(source_repo, paths, capsys):
    prefix, inputs_root = paths
    assert _setup(source_repo, prefix, inputs_root, "--batch", "pbs",
                  "--pbs-directive", "-q long", "--walltime", "24:00:00") == 0
    (source_repo / "README.md").write_text("second\n")
    subprocess.run(["git", "-C", str(source_repo), "commit", "-qam", "second"], check=True,
                   env=dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@x",
                            GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@x"))
    capsys.readouterr()
    # Only the source and prefix: everything else comes from site.json
    assert cli.main(["setup", "--yes", "--source", str(source_repo),
                     "--prefix", str(prefix)]) == 0
    site = json.loads((prefix / "site.json").read_text())
    assert site["batch"]["directives"] == ["-q long"]
    first, second = _records(prefix)
    assert first[1] == "install" and second[1] == "update"
    assert any(f.startswith("version=v0.0-test-1-g") for f in second)
    assert (prefix / "ECCO-EIS" / "README.md").read_text() == "second\n"
    assert not (prefix / "ECCO-EIS.new").exists() and not (prefix / "ECCO-EIS.old").exists()
    assert "Keeping the site settings" in capsys.readouterr().out


def test_update_options_override_and_are_shown(source_repo, paths, capsys):
    prefix, inputs_root = paths
    assert _setup(source_repo, prefix, inputs_root, "--batch", "pbs", "--walltime", "24:00:00") == 0
    capsys.readouterr()
    assert cli.main(["setup", "--yes", "--source", str(source_repo), "--prefix", str(prefix),
                     "--walltime", "48:00:00"]) == 0
    assert json.loads((prefix / "site.json").read_text())["batch"]["walltime"] == "48:00:00"
    assert "batch.walltime: 24:00:00 -> 48:00:00" in capsys.readouterr().out


def test_failed_unpack_leaves_the_install_working(source_repo, paths, monkeypatch):
    prefix, inputs_root = paths
    assert _setup(source_repo, prefix, inputs_root, "--batch", "none") == 0

    def broken(source, destination):
        os.makedirs(destination)
        raise SetupError("unpack failed (test)")
    monkeypatch.setattr(install, "unpack_source", broken)
    assert cli.main(["setup", "--yes", "--source", str(source_repo),
                     "--prefix", str(prefix)]) == 2
    assert not (prefix / "ECCO-EIS.new").exists()
    assert (prefix / "ECCO-EIS" / "VERSION").read_text().strip() == "v0.0-test"
    assert len(_records(prefix)) == 1
    assert _run_emu(prefix, "--version").returncode == 0


# ---- refusals ----

def test_dirty_checkout_is_refused(source_repo, paths, capsys):
    prefix, inputs_root = paths
    (source_repo / "README.md").write_text("edited\n")
    assert _setup(source_repo, prefix, inputs_root, "--batch", "none") == 2
    err = capsys.readouterr().err
    assert "uncommitted changes" in err and "README.md" in err and "--allow-dirty" in err
    assert not prefix.exists()


def test_allow_dirty_installs_and_records_it(source_repo, paths):
    prefix, inputs_root = paths
    (source_repo / "README.md").write_text("edited\n")
    assert _setup(source_repo, prefix, inputs_root, "--batch", "none", "--allow-dirty") == 0
    assert (prefix / "ECCO-EIS" / "VERSION").read_text().strip() == "v0.0-test-dirty"
    assert "version=v0.0-test-dirty" in _records(prefix)[0]
    # The archive holds the last commit, not the uncommitted edit
    assert (prefix / "ECCO-EIS" / "README.md").read_text() == "test source\n"


def test_yes_with_a_missing_answer_exits_2(source_repo, tmp_path, capsys):
    assert cli.main(["setup", "--yes", "--source", str(source_repo),
                     "--prefix", str(tmp_path / "emu")]) == 2
    assert "--inputs-root" in capsys.readouterr().err
    assert not (tmp_path / "emu").exists()


def test_unwritable_prefix_is_refused(source_repo, tmp_path, capsys):
    if os.geteuid() == 0:
        pytest.skip("root can write anywhere")
    ro = tmp_path / "ro"
    ro.mkdir(mode=0o555)
    assert _setup(source_repo, ro / "emu", tmp_path / "inputs", "--batch", "none") == 2
    assert "Can't write to" in capsys.readouterr().err


def test_bad_site_settings_are_refused_before_installing(source_repo, paths, capsys):
    prefix, inputs_root = paths
    assert _setup(source_repo, prefix, inputs_root, "--batch", "pbs", "--walltime", "24h") == 2
    assert "batch.walltime" in capsys.readouterr().err
    assert not prefix.exists()


def test_not_a_git_checkout(paths, tmp_path, capsys):
    prefix, inputs_root = paths
    assert _setup(tmp_path, prefix, inputs_root, "--batch", "none") == 2
    assert "not a git checkout" in capsys.readouterr().err


# ---- the inputs root ----

def test_existing_inputs_are_never_changed(source_repo, paths):
    prefix, inputs_root = paths
    inputs_root.mkdir()
    existing = inputs_root / "v4r4-llc90-flux" / "emu_ref"
    existing.mkdir(parents=True)
    data = existing / "XC.data"
    data.write_text("x")
    data.chmod(0o600)
    existing.chmod(0o700)
    before = (data.stat().st_mode, data.stat().st_mtime_ns, existing.stat().st_mode)
    assert _setup(source_repo, prefix, inputs_root, "--batch", "none") == 0
    assert (data.stat().st_mode, data.stat().st_mtime_ns, existing.stat().st_mode) == before


def test_parents_closed_to_others_are_listed(source_repo, tmp_path, capsys):
    closed = tmp_path / "closed"
    closed.mkdir(mode=0o700)
    try:
        assert _setup(source_repo, closed / "emu", closed / "inputs", "--batch", "none") == 0
        out = capsys.readouterr().out
        assert f"chmod o+x {closed}" in out
    finally:
        closed.chmod(0o755)


def test_default_python_is_not_a_virtual_environment(monkeypatch, tmp_path):
    base = tmp_path / "base"
    (base / "bin").mkdir(parents=True)
    exe = base / "bin" / f"python{sys.version_info[0]}.{sys.version_info[1]}"
    exe.write_text("#!/bin/sh\n")
    exe.chmod(0o755)
    monkeypatch.setattr(sys, "prefix", str(tmp_path / "venv"))
    monkeypatch.setattr(sys, "base_prefix", str(base))
    assert install.default_python() == str(exe)
    monkeypatch.setattr(sys, "prefix", str(base))
    assert install.default_python() == sys.executable


# ---- guided questions ----

@pytest.fixture
def ask(monkeypatch):
    """Scripted answers for input(), as at a terminal; records the prompts."""
    state = {"queue": [], "prompts": []}

    def fake_input(prompt=""):
        state["prompts"].append(prompt)
        if not state["queue"]:
            pytest.fail(f"unexpected prompt: {prompt!r}")
        return state["queue"].pop(0)
    monkeypatch.setattr("builtins.input", fake_input)
    monkeypatch.setattr(cli, "_interactive", lambda: True)
    monkeypatch.setattr(guided, "detect_batch", lambda: "none")
    monkeypatch.setattr(guided, "detect_front_end", lambda: None)

    def give(*answers):
        state["queue"].extend(answers)
        return state
    return give


def _guided(source, *extra):
    return cli.main(["setup", "--source", str(source), "--python", PYTHON] + list(extra))


def test_guided_questions_in_order(source_repo, paths, ask, capsys):
    prefix, inputs_root = paths
    state = ask(str(prefix), str(inputs_root), "1",                 # prefix, inputs, PBS
                "-l select=1:ncpus=40:model=cas_ait", "#PBS -q long", "",
                "", "pfe", "", "", "")                      # walltime, front end, images, go
    assert _guided(source_repo) == 0
    prompts = state["prompts"]
    assert prompts[0].startswith("Install directory") and f"[{source_repo.parent / 'emu'}]" in prompts[0]
    assert prompts[1].startswith("Directory for input files")
    assert prompts[2].startswith("Choice [2]")                      # detected: no qsub
    assert prompts[3].startswith("#PBS line")
    assert prompts[6].startswith("Default walltime") and "[24:00:00]" in prompts[6]
    assert prompts[7].startswith("Front-end host")
    assert prompts[8].startswith("MITgcm image") and "Enter to skip" in prompts[8]
    assert prompts[9].startswith("Tools image")
    assert prompts[10].startswith("Install now?")
    out = capsys.readouterr().out
    assert (f"emu setup --source {source_repo} --prefix {prefix} --inputs-root {inputs_root}"
            in out)
    assert "--pbs-directive '-q long'" in out and "--front-end pfe --yes" in out
    site = json.loads((prefix / "site.json").read_text())
    assert site["batch"] == {"system": "pbs", "walltime": "24:00:00", "front_end": "pfe",
                             "directives": ["-l select=1:ncpus=40:model=cas_ait", "-q long"]}


def test_guided_no_batch_asks_no_pbs_questions(source_repo, paths, ask):
    prefix, inputs_root = paths
    state = ask(str(prefix), str(inputs_root), "", "", "", "")  # none (detected), no images
    assert _guided(source_repo) == 0
    assert len(state["prompts"]) == 6
    assert json.loads((prefix / "site.json").read_text())["batch"] == {"system": "none"}


def test_guided_options_given_are_not_asked(source_repo, paths, ask):
    prefix, inputs_root = paths
    state = ask("")  # only the confirmation
    assert _guided(source_repo, "--prefix", str(prefix), "--inputs-root", str(inputs_root),
                   "--batch", "none", "--mitgcm-image", "none", "--tools-image", "none") == 0
    assert [p[:11] for p in state["prompts"]] == ["Install now"]


def test_guided_declined_installs_nothing(source_repo, paths, ask, capsys):
    prefix, inputs_root = paths
    ask(str(prefix), str(inputs_root), "", "", "", "n")
    assert _guided(source_repo) == 0
    assert "Not installed." in capsys.readouterr().out
    assert not prefix.exists() and not inputs_root.exists()


@pytest.mark.skipif(os.geteuid() == 0, reason="root can write anywhere")
def test_guided_unwritable_prefix_is_asked_again(source_repo, paths, ask, tmp_path, capsys):
    prefix, inputs_root = paths
    ro = tmp_path / "ro"
    ro.mkdir(mode=0o555)
    try:
        ask(str(ro / "emu"), str(prefix), str(inputs_root), "", "", "", "")
        assert _guided(source_repo) == 0
        assert "Can't write to" in capsys.readouterr().out
        assert (prefix / "bin" / "emu").exists()
    finally:
        ro.chmod(0o755)


def test_guided_non_empty_prefix_is_asked_again(source_repo, paths, ask, tmp_path, capsys):
    prefix, inputs_root = paths
    busy = tmp_path / "busy"
    busy.mkdir()
    (busy / "something").write_text("x")
    ask(str(busy), str(prefix), str(inputs_root), "", "", "", "")
    assert _guided(source_repo) == 0
    assert "is not empty and is not an EMU install" in capsys.readouterr().out


def test_guided_low_space_keep_or_another(source_repo, paths, ask, tmp_path, monkeypatch, capsys):
    prefix, inputs_root = paths
    small = tmp_path / "small"

    def space(path, needed_bytes, needed_files, **kw):
        if str(path).startswith(str(small)):
            return checks.CheckResult(checks.PROBLEM, "Not enough space (test)")
        return checks.CheckResult(checks.OK, "Enough space (test)")
    monkeypatch.setattr(checks, "check_space", space)
    # Low space: 1) another directory; then the second one is fine
    ask(str(prefix), str(small), "1", str(inputs_root), "", "", "", "")
    assert _guided(source_repo) == 0
    assert json.loads((prefix / "site.json").read_text())["inputs_root"] == str(inputs_root)
    assert "Not enough space (test)" in capsys.readouterr().out


def test_guided_low_space_kept(source_repo, paths, ask, tmp_path, monkeypatch):
    prefix, _ = paths
    small = tmp_path / "small"
    monkeypatch.setattr(checks, "check_space", lambda *a, **k: checks.CheckResult(
        checks.WARNING, "Little room (test)"))
    ask(str(prefix), str(small), "2", "", "", "", "")
    assert _guided(source_repo) == 0
    assert json.loads((prefix / "site.json").read_text())["inputs_root"] == str(small)


def test_guided_update_keeps_the_settings(source_repo, paths, ask, capsys):
    prefix, inputs_root = paths
    assert _setup(source_repo, prefix, inputs_root, "--batch", "pbs",
                  "--pbs-directive", "-q long", "--walltime", "24:00:00") == 0
    capsys.readouterr()
    state = ask(str(prefix), "", "")  # prefix, keep settings, update
    assert _guided(source_repo) == 0
    out = capsys.readouterr().out
    assert "is an EMU install: it will be updated" in out and "#PBS -q long" in out
    assert state["prompts"][1].startswith("Keep these settings?")
    assert state["prompts"][2].startswith("Update now?")
    assert [r[1] for r in _records(prefix)] == ["install", "update"]
    assert json.loads((prefix / "site.json").read_text())["batch"]["directives"] == ["-q long"]


def test_guided_update_change_a_setting(source_repo, paths, ask, capsys):
    prefix, inputs_root = paths
    assert _setup(source_repo, prefix, inputs_root, "--batch", "pbs",
                  "--pbs-directive", "-q long", "--walltime", "24:00:00") == 0
    capsys.readouterr()
    # Change: inputs root kept (Enter), PBS kept (Enter), lines kept (Enter),
    # walltime 48:00:00, no front end, update
    ask(str(prefix), "n", "", "", "", "48:00:00", "", "", "", "")
    assert _guided(source_repo) == 0
    site = json.loads((prefix / "site.json").read_text())
    assert site["batch"]["walltime"] == "48:00:00" and site["batch"]["directives"] == ["-q long"]
    assert site["inputs_root"] == str(inputs_root)
    assert "batch.walltime: 24:00:00 -> 48:00:00" in capsys.readouterr().out


def test_guided_bad_walltime_is_asked_again(source_repo, paths, ask, capsys):
    prefix, inputs_root = paths
    ask(str(prefix), str(inputs_root), "1", "", "24h", "12:00:00", "", "", "", "")
    assert _guided(source_repo) == 0
    assert "Please give hours:minutes:seconds" in capsys.readouterr().out
    assert json.loads((prefix / "site.json").read_text())["batch"]["walltime"] == "12:00:00"


def test_guided_dirty_checkout_stops_before_questions(source_repo, ask, capsys):
    (source_repo / "README.md").write_text("edited\n")
    state = ask()
    assert _guided(source_repo) == 2
    assert state["prompts"] == [] and "uncommitted changes" in capsys.readouterr().err


def test_guided_end_of_input_installs_nothing(source_repo, paths, monkeypatch, capsys):
    prefix, _ = paths
    monkeypatch.setattr(cli, "_interactive", lambda: True)

    def eof(prompt=""):
        raise EOFError
    monkeypatch.setattr("builtins.input", eof)
    assert _guided(source_repo) == 2
    assert "nothing was installed" in capsys.readouterr().err and not prefix.exists()


def test_detect_front_end(tmp_path):
    rc = tmp_path / "ballastrc"
    rc.write_text("data_host pbspl1\nhosts_pfe pfe20 pfe21\n")
    assert guided.detect_front_end(str(rc)) == "pfe"
    rc.write_text("data_host x\n")
    assert guided.detect_front_end(str(rc)) is None
    assert guided.detect_front_end(str(tmp_path / "none")) is None


def test_checkout_launcher_runs_setup(source_repo, tmp_path):
    # python/bin/emu runs emu from a checkout, e.g. for the first `emu setup`
    launcher = os.path.join(os.path.dirname(__file__), "..", "bin", "emu")
    env = {"PATH": os.path.dirname(PYTHON) + ":/usr/bin:/bin", "HOME": str(tmp_path)}
    result = subprocess.run([launcher, "--version"], capture_output=True, text=True, env=env,
                            cwd=str(tmp_path))
    assert result.returncode == 0 and result.stdout.startswith("emu ")
    result = subprocess.run(
        [launcher, "setup", "--yes", "--source", str(source_repo), "--prefix",
         str(tmp_path / "emu"), "--inputs-root", str(tmp_path / "in"), "--batch", "none",
         "--python", PYTHON], capture_output=True, text=True, env=env, cwd=str(tmp_path))
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "emu" / "bin" / "emu").exists()
    result = subprocess.run([launcher, "--version"], capture_output=True, text=True,
                            env=dict(env, EMU_PYTHON="/nonexistent/python3"))
    assert result.returncode != 0


# ---- the Singularity images ----

FAKE_INSPECT = """#!/bin/sh
# fake singularity: `inspect --labels IMG` prints IMG.labels
[ "$1" = inspect ] || exit 9
for a in "$@"; do img=$a; done
cat "$img.labels" 2>/dev/null || { echo "no image $img" >&2; exit 1; }
"""


@pytest.fixture
def images(tmp_path, monkeypatch):
    """A fake singularity on PATH, and a maker of fake images with labels."""
    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir()
    (bin_dir / "singularity").write_text(FAKE_INSPECT)
    (bin_dir / "singularity").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")

    def make(name, kind, release="v4r4-llc90-flux"):
        # The image file and its labels, as `singularity inspect --labels` shows them
        image = tmp_path / "sif" / name
        image.parent.mkdir(exist_ok=True)
        image.write_text("sif")
        lines = [f"org.ecco.emu.image: {kind}"] if kind else []
        lines += [f"org.ecco.emu.release: {release}"] if release else []
        lines.append("org.ecco.emu.version: v0.0-test")
        (tmp_path / "sif" / (name + ".labels")).write_text("\n".join(lines) + "\n")
        return image
    return make


def _site(prefix):
    return json.loads((prefix / "site.json").read_text())


def test_images_written_to_site_json(source_repo, paths, images):
    prefix, inputs_root = paths
    mitgcm, tools = images("m.sif", "mitgcm"), images("t.sif", "tools")
    assert _setup(source_repo, prefix, inputs_root, "--batch", "none", "--runner", "singularity",
                  "--mitgcm-image", str(mitgcm), "--tools-image", str(tools)) == 0
    site = _site(prefix)
    assert site["runner"] == "singularity"
    assert site["images"] == {"mitgcm": str(mitgcm), "tools": str(tools)}


def test_image_implies_the_singularity_runner(source_repo, paths, images):
    prefix, inputs_root = paths
    tools = images("t.sif", "tools")
    assert _setup(source_repo, prefix, inputs_root, "--batch", "none",
                  "--tools-image", str(tools)) == 0
    site = _site(prefix)
    assert site["runner"] == "singularity" and site["images"] == {"tools": str(tools)}


def test_no_images_leaves_site_json_as_before(source_repo, paths):
    prefix, inputs_root = paths
    assert _setup(source_repo, prefix, inputs_root, "--batch", "none") == 0
    site = _site(prefix)
    assert "runner" not in site and "images" not in site


@pytest.mark.parametrize("kind, release, expected", [
    ("tools", "v4r4-llc90-flux", "not an EMU mitgcm image"),     # the other image
    (None, "v4r4-llc90-flux", "(missing)"),                     # no image label
    ("mitgcm", "v5-other", "is for release v5-other"),          # wrong release
    ("mitgcm", None, "is for release (missing)"),               # no release label
])
def test_wrong_image_is_refused(source_repo, paths, images, capsys, kind, release, expected):
    prefix, inputs_root = paths
    image = images("x.sif", kind, release)
    assert _setup(source_repo, prefix, inputs_root, "--batch", "none",
                  "--mitgcm-image", str(image)) == 2
    assert expected in capsys.readouterr().err
    assert not prefix.exists()


def test_missing_image_is_refused(source_repo, paths, images, tmp_path, capsys):
    prefix, inputs_root = paths
    assert _setup(source_repo, prefix, inputs_root, "--batch", "none",
                  "--tools-image", str(tmp_path / "nope.sif")) == 2
    assert "doesn't exist" in capsys.readouterr().err


def test_update_keeps_the_images_and_none_removes_one(source_repo, paths, images, capsys):
    prefix, inputs_root = paths
    mitgcm, tools = images("m.sif", "mitgcm"), images("t.sif", "tools")
    assert _setup(source_repo, prefix, inputs_root, "--batch", "none",
                  "--mitgcm-image", str(mitgcm), "--tools-image", str(tools)) == 0
    # An update with no image options keeps both
    assert cli.main(["setup", "--yes", "--source", str(source_repo),
                     "--prefix", str(prefix)]) == 0
    assert _site(prefix)["images"] == {"mitgcm": str(mitgcm), "tools": str(tools)}
    capsys.readouterr()
    # A new tools image is shown as a change; 'none' removes the MITgcm one
    tools2 = images("t2.sif", "tools")
    assert cli.main(["setup", "--yes", "--source", str(source_repo), "--prefix", str(prefix),
                     "--tools-image", str(tools2), "--mitgcm-image", "none"]) == 0
    assert _site(prefix)["images"] == {"tools": str(tools2)}
    out = capsys.readouterr().out
    assert f"images.tools: {tools} -> {tools2}" in out
    assert f"images.mitgcm: {mitgcm} -> (none)" in out


def test_guided_asks_for_the_images(source_repo, paths, ask, images, capsys):
    prefix, inputs_root = paths
    mitgcm, tools = images("m.sif", "mitgcm"), images("t.sif", "tools")
    # A tools image given for the MITgcm one is refused and asked again
    state = ask(str(prefix), str(inputs_root), "", str(tools), str(mitgcm), str(tools), "")
    assert _guided(source_repo) == 0
    prompts = state["prompts"]
    assert prompts[3].startswith("MITgcm image") and prompts[4].startswith("MITgcm image")
    assert prompts[5].startswith("Tools image")
    out = capsys.readouterr().out
    assert "not an EMU mitgcm image" in out
    assert f"--mitgcm-image {mitgcm} --tools-image {tools} --yes" in out
    assert _site(prefix)["images"] == {"mitgcm": str(mitgcm), "tools": str(tools)}
    assert _site(prefix)["runner"] == "singularity"


def test_guided_skipping_one_image(source_repo, paths, ask, images):
    prefix, inputs_root = paths
    tools = images("t.sif", "tools")
    ask(str(prefix), str(inputs_root), "", "", str(tools), "")
    assert _guided(source_repo) == 0
    assert _site(prefix)["images"] == {"tools": str(tools)}


def test_guided_update_keeps_the_images(source_repo, paths, ask, images, capsys):
    prefix, inputs_root = paths
    mitgcm, tools = images("m.sif", "mitgcm"), images("t.sif", "tools")
    assert _setup(source_repo, prefix, inputs_root, "--batch", "none",
                  "--mitgcm-image", str(mitgcm), "--tools-image", str(tools)) == 0
    capsys.readouterr()
    # Changing settings: inputs and batch kept; the images are offered with
    # the saved paths as defaults (Enter keeps one), 'none' drops the other
    state = ask(str(prefix), "n", "", "", "", "none", "")
    assert _guided(source_repo) == 0
    out = capsys.readouterr().out
    assert f"mitgcm image:  {mitgcm}" in out
    assert f"[{mitgcm}]" in state["prompts"][4]
    assert _site(prefix)["images"] == {"mitgcm": str(mitgcm)}
