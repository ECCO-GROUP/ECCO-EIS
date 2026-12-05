"""Tests for --time-limit: a fetch or verify stops cleanly at the limit
(as on Ctrl-C), and a hard backstop ends it if it doesn't stop in time.
"""

import hashlib
import json
import os
import subprocess
import sys
import threading
import time
import urllib.request

import pytest

from emu import cli
from emu.inputs import fetch as fetch_mod
from emu.inputs.fetch import EXIT_FAILURES, TIME_LIMIT_STATE, fetch, parse_duration, verify
from emu.inputs.manifest import InventoryEntry
from emu.inputs.state import FetchState
from test_cli_fetch import FILES, _creds, remote  # noqa: F401  (fixture)


# ---- durations ----

@pytest.mark.parametrize("text, seconds", [
    ("23h30m", 23.5 * 3600), ("90m", 5400), ("45s", 45), ("600", 600), ("1h", 3600),
    ("1h2m3s", 3723), ("2d", 2 * 86400), ("0.5h", 1800), ("1410m", 1410 * 60),
])
def test_parse_duration(text, seconds):
    assert parse_duration(text) == seconds


@pytest.mark.parametrize("text", ["", "abc", "1x", "h", "-5m", "0", "0m", "1m1h", "5 m"])
def test_bad_durations(text):
    with pytest.raises(ValueError):
        parse_duration(text)


def test_cli_rejects_a_bad_limit(capsys):
    with pytest.raises(SystemExit) as error:
        cli.main(["inputs", "fetch", "--dir", "d", "--all", "--time-limit", "soon"])
    assert error.value.code == 2
    assert "--time-limit" in capsys.readouterr().err


# ---- a fetch stopped at the limit ----

@pytest.fixture
def slow(drive_server, tmp_path):
    """Many small files from a server that takes 0.1 s per request."""
    entries = []
    for i in range(40):
        content = f"file {i}\n".encode() * 50
        drive_server.add_file(f"d/f{i:02d}.data", content)
        entries.append(InventoryEntry(f"d/f{i:02d}.data", len(content),
                                      hashlib.md5(content).hexdigest()))
    drive_server.delay = 0.1
    root = tmp_path / "in"

    def run(**kw):
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        return fetch(entries, drive_server.url, str(root),
                     (drive_server.username, drive_server.password), jobs=2, tries=1,
                     sleep=lambda s: None, opener=opener, live=False, tick_seconds=0.05,
                     log_interval=0, **kw)
    return entries, root, run


def test_fetch_stops_at_the_limit_and_a_rerun_completes(slow):
    entries, root, run = slow
    started = time.monotonic()
    summary = run(time_limit=0.5)
    assert time.monotonic() - started < 5
    assert summary.time_limit_reached and summary.interrupted
    assert summary.exit_code == EXIT_FAILURES
    assert 0 < summary.downloaded < len(entries) and summary.not_attempted > 0
    assert not (root / ".emu_fetch.lock").exists()
    assert len(FetchState(str(root / ".emu_fetch_state")).load_verified()) == summary.downloaded
    snap = json.loads((root / ".emu_fetch_progress.json").read_text())
    assert snap["state"] == TIME_LIMIT_STATE == "stopped at time limit"
    assert "stopped at time limit:" in (root / "fetch_progress.log").read_text()

    rerun = run()
    assert rerun.exit_code == 0 and not rerun.time_limit_reached
    assert rerun.downloaded == len(entries) - summary.downloaded


def test_no_limit_means_no_stop(slow):
    entries, root, run = slow
    summary = run(time_limit=None)
    assert summary.exit_code == 0 and not summary.time_limit_reached


def test_status_shows_the_time_limit_stop(slow, capsys):
    from emu.inputs.status import collect_status, format_status
    entries, root, run = slow
    run(time_limit=0.3)
    assert "Last fetch stopped at time limit at" in format_status(collect_status(entries, str(root)))


# ---- the backstop ----

def test_backstop_ends_a_run_that_does_not_stop(slow, monkeypatch):
    # A worker stuck in a call that never checks the stop event (e.g. an
    # md5 of a file on a hung filesystem): after limit + grace the
    # backstop releases the lock and exits at once with code 1
    entries, root, run = slow
    release = threading.Event()
    exits = []

    def stuck_transfer(*args, **kw):
        release.wait(10)
        raise RuntimeError("never reached in time")
    monkeypatch.setattr(fetch_mod, "transfer_file", stuck_transfer)

    def fake_exit(code):
        exits.append(code)
        release.set()
    monkeypatch.setattr(fetch_mod, "_hard_exit", fake_exit)
    run(time_limit=0.2, grace=0.3)
    assert exits == [EXIT_FAILURES]
    assert "did not stop within" in (root / "fetch_progress.log").read_text()


def test_backstop_in_a_real_process_exits_1_and_releases_the_lock(tmp_path):
    # End to end: a child process whose only worker hangs; the backstop
    # must end it with exit status 1 and no lock left behind
    root = tmp_path / "in"
    code = f"""
import sys, threading
sys.path.insert(0, {os.path.join(os.path.dirname(__file__), "..")!r})
from emu.inputs import fetch as f
from emu.inputs.manifest import InventoryEntry
f.transfer_file = lambda *a, **k: threading.Event().wait()
f.fetch([InventoryEntry("a.data", 1, "x")], lambda p: "http://127.0.0.1:1/" + p, {str(root)!r},
        ("u", "p"), jobs=1, live=False, tick_seconds=0.05, time_limit=0.2, grace=0.3)
print("returned normally")
"""
    started = time.monotonic()
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=30)
    assert proc.returncode == EXIT_FAILURES, proc.stderr
    assert "returned normally" not in proc.stdout
    assert time.monotonic() - started < 10
    assert not (root / ".emu_fetch.lock").exists()
    assert "did not stop within" in (root / "fetch_progress.log").read_text()


# ---- verify ----

def test_verify_stops_at_the_limit(tmp_path, monkeypatch):
    root = tmp_path / "in"
    entries = []
    for i in range(30):
        content = os.urandom(100)
        (root / "d").mkdir(parents=True, exist_ok=True)
        (root / "d" / f"f{i}").write_bytes(content)
        entries.append(InventoryEntry(f"d/f{i}", 100, hashlib.md5(content).hexdigest()))
    real_check = fetch_mod.check_file
    monkeypatch.setattr(fetch_mod, "check_file",
                        lambda e, r: (time.sleep(0.05), real_check(e, r))[1])
    summary = verify(entries, str(root), jobs=1, live=False, tick_seconds=0.05,
                     log_interval=0, time_limit=0.3)
    assert summary.interrupted and summary.time_limit_reached
    assert 0 < summary.ok < len(entries)
    assert json.loads((root / ".emu_fetch_progress.json").read_text())["state"] == \
        "stopped at time limit"


# ---- the command ----

def test_cli_time_limit_message(remote, tmp_path, monkeypatch, capsys):
    remote.delay = 0.3
    code = cli.main(["inputs", "fetch", "--dir", str(tmp_path / "in"), "--all",
                     "--jobs", "1", "--time-limit", "0.4s"] + _creds(remote))
    assert code == EXIT_FAILURES
    out = capsys.readouterr().out
    assert "Stopped at the time limit (0.4s)" in out and "Interrupted" not in out
    assert "Run the same command again to continue." in out


def test_built_command_keeps_the_time_limit(remote, tmp_path):
    args = cli.build_parser(guided=True).parse_args(
        ["inputs", "fetch", "--dir", "/d", "--all", "--time-limit", "23h30m"])
    assert "--time-limit 23h30m" in cli.built_command(args)
