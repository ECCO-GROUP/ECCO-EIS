"""Tests for the PBS job script renderer (emu.inputs.batch). The scripts
are checked with `bash -n` and run with fake ssh, ssh-balance and emu
commands, as the hand-written pbs_emu_fetch.sh it replaces was (fbc3e26).
"""

import os
import shutil
import subprocess

import pytest

from emu.inputs import batch

EMU = "/nobackup/me/emu/bin/emu"
FETCH = ["inputs", "fetch", "--dir", "/nobackup/me/emu_inputs/v4r4-llc90-flux", "--all",
         "--release", "v4r4-llc90-flux"]
SYSTEM = ["-l select=1:ncpus=40:model=cas_ait", "-q long"]
PERSONAL = ["-W group_list=g26113"]

pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")


def _render(tmp_path, front_end=None, walltime="24:00:00", **kw):
    return batch.render_pbs(EMU, FETCH, SYSTEM + PERSONAL, walltime, str(tmp_path / "batch"),
                            front_end=front_end, **kw)


def _directives(text):
    return [line[len("#PBS "):] for line in text.splitlines() if line.startswith("#PBS ")]


# ---- the #PBS lines and the limit ----

def test_pbs_lines_in_order(tmp_path):
    text = _render(tmp_path)
    assert text.startswith("#!/bin/bash\n")
    assert _directives(text) == [
        "-S /bin/bash", "-N emu_fetch", "-j oe", f"-o {tmp_path / 'batch'}/",
        "-l walltime=24:00:00", "-l select=1:ncpus=40:model=cas_ait", "-q long",
        "-W group_list=g26113"]


def test_script_passes_bash_n(tmp_path):
    for front_end in (None, "pfe"):
        path = tmp_path / f"job_{front_end}.pbs"
        path.write_text(_render(tmp_path, front_end=front_end))
        result = subprocess.run(["bash", "-n", str(path)], capture_output=True, text=True)
        assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("walltime, limit", [
    ("24:00:00", "1410m"), ("48:00:00", "2850m"), ("1:00:00", "30m"),
    ("0:40:00", "20m"), ("0:20:00", "10m"), ("0:10:00", "5m"), ("0:01:30", "45s"),
])
def test_time_limit_leaves_room_before_the_walltime(walltime, limit):
    assert batch.time_limit_for(walltime) == limit


def test_bad_walltime():
    with pytest.raises(ValueError):
        batch.time_limit_for("24h")
    # A trailing newline is refused too
    with pytest.raises(ValueError):
        batch.walltime_seconds("24:00:00\n")


def test_fetch_command_gets_the_time_limit(tmp_path):
    text = _render(tmp_path)
    assert "--time-limit 1410m" in text


def test_paths_with_spaces_are_quoted(tmp_path):
    text = batch.render_pbs("/my emu/bin/emu", ["inputs", "fetch", "--dir", "/in puts", "--all"],
                            [], "1:00:00", str(tmp_path / "batch"))
    assert "fetch=('/my emu/bin/emu' inputs fetch --dir '/in puts' --all --time-limit 30m)" in text
    path = tmp_path / "job.pbs"
    path.write_text(text)
    assert subprocess.run(["bash", "-n", str(path)]).returncode == 0


def test_output_dir_with_spaces_is_refused(tmp_path):
    with pytest.raises(ValueError, match="spaces"):
        batch.render_pbs(EMU, FETCH, [], "1:00:00", str(tmp_path / "b d"))


def test_submit_hint_names_the_script(tmp_path):
    text = _render(tmp_path, script_path="/nobackup/me/batch/emu_fetch_20261205-1500.pbs")
    assert "qsub /nobackup/me/batch/emu_fetch_20261205-1500.pbs" in text


def test_spaces_survive_the_ssh_hop(tmp_path):
    # Run through the fake ssh: the remote shell must get the same arguments
    bin_dir = _fake_bin(tmp_path, reachable=("pfe20",))
    rc = tmp_path / "ballastrc"
    rc.write_text("hosts_pfe pfe20\n")
    text = batch.render_pbs(str(bin_dir / "emu"), ["inputs", "fetch", "--dir", "/in puts/x y",
                                                   "--all"], [], "1:00:00", str(tmp_path / "out"),
                            front_end="pfe", ballastrc=str(rc),
                            ssh_balance=str(bin_dir / "ssh-balance"))
    (tmp_path / "job.pbs").write_text(text)
    env = dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}")
    (bin_dir / "emu").write_text('#!/bin/bash\nprintf "arg<%s>\\n" "$@"\n')
    result = subprocess.run(["bash", str(tmp_path / "job.pbs")], capture_output=True, text=True,
                            env=env)
    assert "arg</in puts/x y>" in result.stdout, result.stdout + result.stderr


def test_no_credentials_in_the_script(tmp_path, monkeypatch):
    monkeypatch.setenv("EMU_WEBDAV_PASSWORD", "s3cret-pass")
    text = _render(tmp_path, front_end="pfe")
    assert "s3cret-pass" not in text and "EMU_WEBDAV_PASSWORD" not in text
    assert "~/.emu_cred" in text  # it says where emu finds them


# ---- running the script with fakes ----

def _fake_bin(tmp_path, reachable=(), balancer="pfe27"):
    """Fake ssh (only `reachable` hosts answer; it runs the remote command
    locally), ssh-balance (prints `balancer`) and emu (prints its
    arguments and exits with $FAKE_EMU_EXIT).
    """
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    (bin_dir / "ssh").write_text(f"""#!/bin/bash
while [[ $1 == -* ]]; do [[ $1 == -o ]] && shift; shift; done
host=$1; shift
case " {' '.join(reachable)} " in
    *" $host "*) echo "ssh to $host" >> {tmp_path}/ssh.log; exec bash -c "$*" ;;
    *) echo "ssh: connect to host $host port 22: No route to host" >&2; exit 255 ;;
esac
""")
    (bin_dir / "ssh-balance").write_text(f"#!/bin/bash\necho {balancer}\n")
    (bin_dir / "emu").write_text("#!/bin/bash\necho \"emu ran on $(hostname -s): $*\"\n"
                                 "exit ${FAKE_EMU_EXIT:-0}\n")
    for f in bin_dir.iterdir():
        f.chmod(0o755)
    return bin_dir


def _run(tmp_path, front_end, reachable=(), hosts="pfe20 pfe21 pfe22 pfe26 pfe27",
         emu_exit=0):
    bin_dir = _fake_bin(tmp_path, reachable)
    rc = tmp_path / "ballastrc"
    if hosts is None:
        rc = tmp_path / "missing_ballastrc"
    else:
        rc.write_text(f"data_host pbspl1\nhosts_pfe {hosts}\n")
    text = batch.render_pbs(str(bin_dir / "emu"), FETCH, SYSTEM, "0:20:00",
                            str(tmp_path / "batch"), front_end=front_end,
                            ballastrc=str(rc), ssh_balance=str(bin_dir / "ssh-balance"))
    script = tmp_path / "job.pbs"
    script.write_text(text)
    env = dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}", FAKE_EMU_EXIT=str(emu_exit))
    return subprocess.run(["bash", str(script)], capture_output=True, text=True, env=env)


def test_without_a_front_end_the_job_fetches_itself(tmp_path):
    result = _run(tmp_path, None)
    assert result.returncode == 0
    assert "emu ran on" in result.stdout and "--time-limit 10m" in result.stdout
    assert "All files in place." in result.stdout
    assert not (tmp_path / "ssh.log").exists()


def test_front_end_skips_unreachable_hosts(tmp_path):
    result = _run(tmp_path, "pfe", reachable=("pfe22",))
    assert result.returncode == 0, result.stdout + result.stderr
    out = result.stdout
    assert "cannot reach pfe27" in out  # the balancer's stale pick, tried first
    assert "fetching on pfe22" in out
    assert "emu ran on" in out and " inputs fetch --dir /nobackup/me/emu_inputs/v4r4-llc90-flux" \
        " --all --release v4r4-llc90-flux --time-limit 10m" in out
    # pfe22 got the check, then the fetch
    assert (tmp_path / "ssh.log").read_text().splitlines() == ["ssh to pfe22", "ssh to pfe22"]


def test_front_end_none_reachable_exits_2(tmp_path):
    result = _run(tmp_path, "pfe", reachable=(), hosts="pfe26 pfe27")
    assert result.returncode == 2
    assert "no front end for 'pfe' could be reached (tried: pfe27 pfe26)" in result.stdout
    assert "emu ran on" not in result.stdout


def test_front_end_without_ballastrc_uses_the_balancer_only(tmp_path):
    result = _run(tmp_path, "pfe", reachable=("pfe27",), hosts=None)
    assert result.returncode == 0 and "fetching on pfe27" in result.stdout


@pytest.mark.parametrize("code, message", [
    (0, "All files in place."),
    (1, "Not finished (stopped at the time limit, or some files failed)"),
    (2, "Could not run the fetch; see the messages above."),
])
def test_exit_status_messages(tmp_path, code, message):
    result = _run(tmp_path, None, emu_exit=code)
    assert result.returncode == code
    assert message in result.stdout
    if code == 1:
        assert "qsub" in result.stdout  # how to continue


def test_same_emu_command_with_and_without_front_end(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    direct = _run(tmp_path / "a", None)
    via = _run(tmp_path / "b", "pfe", reachable=("pfe20", "pfe21", "pfe22", "pfe26", "pfe27"))
    pick = lambda out: [l.split(": ", 1)[1] for l in out.splitlines() if l.startswith("emu ran on")]
    assert pick(direct.stdout) == pick(via.stdout)
