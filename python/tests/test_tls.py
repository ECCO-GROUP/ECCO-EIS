"""Tests for the CA-list fallback (emu.inputs.tls and cli.connect).

The fake ECCO Drive serves HTTPS with a self-signed certificate, which
Python's default CA list can't verify, like ecco.jpl.nasa.gov with the
pkgsrc Python at NAS. Its .crt file plays the system CA list.
"""

import hashlib

import pytest

from emu import cli
from emu.inputs import tls
from emu.releases import Release

CONTENT = b"r" * 500


@pytest.fixture
def https_release(https_drive_server, tmp_path, monkeypatch):
    """A release served by the HTTPS fake drive, with a one-file inventory."""
    https_drive_server.add_file("remote/emu_ref/a.data", CONTENT)
    inventory = tmp_path / "inventory.txt"
    inventory.write_text(f"F|{len(CONTENT)}|{hashlib.md5(CONTENT).hexdigest()}|./emu_ref/a.data\n")
    release = Release(
        name="test-release", base_url=https_drive_server.base_url,
        path_map={"emu_ref": "remote/emu_ref"}, always_group=[],
        tool_groups={"samp": ["emu_ref"]}, inventory_path=str(inventory),
    )
    monkeypatch.setattr(cli, "load_release", lambda name: release)
    # No proxy, and no CA list chosen by the environment unless a test sets one
    for var in ["http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "all_proxy", "ALL_PROXY",
                "SSL_CERT_FILE", "SSL_CERT_DIR"]:
        monkeypatch.delenv(var, raising=False)
    return release


def _auth(server):
    return (server.username, server.password)


def _ca(cert_pem):
    # The certificate alone (without the key) is the CA list that trusts it
    return str(cert_pem.with_suffix(".crt"))


# ---- candidate_openers ----

def test_default_first_then_usable_system_files(tmp_path, self_signed_cert):
    # Missing and malformed CA files are skipped; a good one is used
    bad = tmp_path / "bad.pem"
    bad.write_text("not a certificate")
    names = [ca for ca, _ in tls.candidate_openers(
        [str(tmp_path / "missing.pem"), str(bad), _ca(self_signed_cert)], environ={})]
    assert names == [None, _ca(self_signed_cert)]


def test_user_ca_setting_means_default_only(tmp_path):
    present = tmp_path / "ca.pem"
    present.write_text("")
    for var in tls.CA_ENV_VARS:
        names = [ca for ca, _ in tls.candidate_openers([str(present)], environ={var: "x"})]
        assert names == [None]


# ---- connect ----

def test_falls_back_to_a_system_ca_list(https_drive_server, https_release, self_signed_cert,
                                        tmp_path, capsys):
    opener, problem = cli.connect(https_release, _auth(https_drive_server),
                                  ca_files=[str(tmp_path / "missing.pem"), _ca(self_signed_cert)])
    assert problem is None and opener is not None
    assert f"using the system CA list {_ca(self_signed_cert)}" in capsys.readouterr().out


def test_no_ca_list_verifies(https_drive_server, https_release, tmp_path):
    opener, problem = cli.connect(https_release, _auth(https_drive_server), ca_files=[])
    assert opener is None
    assert "could not be verified" in problem and "SSL_CERT_FILE" in problem
    assert "none found" in problem


def test_user_ca_setting_is_respected(https_drive_server, https_release, self_signed_cert,
                                      tmp_path, monkeypatch):
    # A wrong SSL_CERT_FILE is not overridden by the system lists
    wrong = tmp_path / "wrong.pem"
    wrong.write_text("")
    monkeypatch.setenv("SSL_CERT_FILE", str(wrong))
    opener, problem = cli.connect(https_release, _auth(https_drive_server),
                                  ca_files=[_ca(self_signed_cert)])
    assert opener is None
    assert f"SSL_CERT_FILE={wrong}" in problem


def test_bad_credentials_still_reported(https_drive_server, https_release, self_signed_cert):
    opener, problem = cli.connect(https_release, ("testuser", "wrong"),
                                  ca_files=[_ca(self_signed_cert)])
    assert opener is None and "rejected the credentials" in problem


# ---- end to end ----

def test_fetch_over_https_with_the_fallback(https_drive_server, https_release, self_signed_cert,
                                           tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(tls, "SYSTEM_CA_FILES", [_ca(self_signed_cert)])
    root = tmp_path / "in"
    code = cli.main(["inputs", "fetch", "--dir", str(root), "--all",
                     "--user", https_drive_server.username,
                     "--password", https_drive_server.password])
    assert code == 0
    assert (root / "emu_ref/a.data").read_bytes() == CONTENT
    assert "using the system CA list" in capsys.readouterr().out
