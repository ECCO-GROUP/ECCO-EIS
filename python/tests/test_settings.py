"""Tests for the site and personal settings (emu.settings)."""

import json
import os

import pytest

from emu import settings
from emu.settings import SettingsError

SITE = {
    "inputs_root": "/nobackup/me/emu_inputs",
    "python": "/usr/bin/python3",
    "batch": {"system": "pbs",
              "directives": ["-l select=1:ncpus=40:model=cas_ait", "-q long"],
              "walltime": "24:00:00",
              "front_end": "pfe"},
}


def _install(tmp_path, content):
    """An install directory whose site.json holds content (a dict or raw text)."""
    prefix = tmp_path / "emu"
    prefix.mkdir()
    text = content if isinstance(content, str) else json.dumps(content)
    (prefix / "site.json").write_text(text)
    return {"EMU_HOME": str(prefix)}


# ---- site settings ----

def test_no_emu_home_means_no_site_settings():
    assert settings.load_site({}) is None
    assert settings.load_site({"EMU_HOME": ""}) is None


def test_site_settings_read(tmp_path):
    site = settings.load_site(_install(tmp_path, SITE))
    assert site.inputs_root == "/nobackup/me/emu_inputs"
    assert site.python == "/usr/bin/python3"
    assert site.batch_system == "pbs"
    assert site.directives == ["-l select=1:ncpus=40:model=cas_ait", "-q long"]
    assert site.walltime == "24:00:00"
    assert site.front_end == "pfe"


def test_batch_section_is_optional(tmp_path):
    site = settings.load_site(_install(tmp_path, {"inputs_root": "/data/emu"}))
    assert site.batch_system == "none"
    assert site.directives == [] and site.walltime is None and site.front_end is None


def test_unknown_keys_are_ignored(tmp_path):
    # A newer EMU may add settings; an older one must still read the file
    site = settings.load_site(_install(tmp_path, dict(SITE, images_root="/x")))
    assert site.inputs_root == SITE["inputs_root"]


def test_runner_and_images_read(tmp_path):
    # The runner and the two images, as emu setup writes them
    content = dict(SITE, runner="singularity",
                   images={"mitgcm": "/sif/emu-mitgcm.sif", "tools": "/sif/emu-tools.sif"})
    site = settings.load_site(_install(tmp_path, content))
    assert site.runner == "singularity"
    assert site.mitgcm_image == "/sif/emu-mitgcm.sif"
    assert site.tools_image == "/sif/emu-tools.sif"


def test_runner_and_images_absent_are_none(tmp_path):
    # A download-only install has neither; it reads as before
    site = settings.load_site(_install(tmp_path, SITE))
    assert site.runner is None
    assert site.mitgcm_image is None and site.tools_image is None


def test_images_may_be_given_one_at_a_time(tmp_path):
    # Each image is optional on its own
    site = settings.load_site(_install(tmp_path, dict(SITE, images={"tools": "/sif/t.sif"})))
    assert site.tools_image == "/sif/t.sif" and site.mitgcm_image is None


def test_emu_home_without_site_json(tmp_path):
    with pytest.raises(SettingsError, match="site.json"):
        settings.load_site({"EMU_HOME": str(tmp_path)})


@pytest.mark.parametrize("content, problem", [
    ("{not json", "not valid JSON"),
    ("[]", "must be a JSON object"),
    ({}, "inputs_root"),
    ({"inputs_root": 5}, "inputs_root"),
    ({"inputs_root": "relative/path"}, "absolute"),
    ({"inputs_root": "/d", "python": 3}, "python"),
    ({"inputs_root": "/d", "batch": []}, "batch"),
    ({"inputs_root": "/d", "batch": {"system": "slurm"}}, "batch.system"),
    ({"inputs_root": "/d", "batch": {"system": "pbs", "directives": "-q long"}}, "batch.directives"),
    ({"inputs_root": "/d", "batch": {"system": "pbs", "directives": [1]}}, "batch.directives"),
    ({"inputs_root": "/d", "batch": {"system": "pbs", "walltime": "24h"}}, "batch.walltime"),
    ({"inputs_root": "/d", "batch": {"system": "pbs", "walltime": "24:00:00\n"}},
     "batch.walltime"),
    ({"inputs_root": "/d", "batch": {"system": "pbs", "front_end": 1}}, "batch.front_end"),
    ({"inputs_root": "/d", "runner": "docker"}, "runner"),
    ({"inputs_root": "/d", "runner": 1}, "runner"),
    ({"inputs_root": "/d", "images": []}, "images"),
    ({"inputs_root": "/d", "images": {"mitgcm": 1}}, "images.mitgcm"),
    ({"inputs_root": "/d", "images": {"mitgcm": "rel/m.sif"}}, "images.mitgcm"),
    ({"inputs_root": "/d", "images": {"tools": ""}}, "images.tools"),
    ({"inputs_root": "/d", "images": {"tools": "t.sif"}}, "images.tools"),
])
def test_bad_site_json_names_the_file_and_the_problem(tmp_path, content, problem):
    env = _install(tmp_path, content)
    with pytest.raises(SettingsError) as error:
        settings.load_site(env)
    assert os.path.join(env["EMU_HOME"], "site.json") in str(error.value)
    assert problem in str(error.value)


# ---- personal settings ----

def test_personal_settings_missing_is_empty(tmp_path):
    assert settings.load_personal(home=str(tmp_path)) == {}


def test_save_personal_creates_private_files(tmp_path):
    settings.save_personal({"pbs": {"directives": ["-W group_list=g26113"]}}, home=str(tmp_path))
    directory = tmp_path / ".emu"
    assert directory.stat().st_mode & 0o777 == 0o700
    assert (directory / "settings.json").stat().st_mode & 0o777 == 0o600
    assert settings.load_personal(home=str(tmp_path)) == {
        "pbs": {"directives": ["-W group_list=g26113"]}}


def test_save_personal_keeps_other_keys(tmp_path):
    settings.save_personal({"pbs": {"directives": ["-W group_list=g1"]}, "other": {"a": 1}},
                           home=str(tmp_path))
    settings.save_personal({"pbs": {"directives": ["-W group_list=g2"]}}, home=str(tmp_path))
    assert settings.load_personal(home=str(tmp_path)) == {
        "pbs": {"directives": ["-W group_list=g2"]}, "other": {"a": 1}}


def test_save_personal_tightens_an_existing_directory(tmp_path):
    (tmp_path / ".emu").mkdir(mode=0o755)
    settings.save_personal({"pbs": {"directives": []}}, home=str(tmp_path))
    assert (tmp_path / ".emu").stat().st_mode & 0o777 == 0o700


@pytest.mark.parametrize("text, problem", [
    ("{oops", "not valid JSON"),
    ("[]", "must be a JSON object"),
    ('{"pbs": []}', "pbs"),
    ('{"pbs": {"directives": "-W x"}}', "pbs.directives"),
])
def test_bad_personal_settings_name_the_file(tmp_path, text, problem):
    (tmp_path / ".emu").mkdir()
    path = tmp_path / ".emu" / "settings.json"
    path.write_text(text)
    with pytest.raises(SettingsError) as error:
        settings.load_personal(home=str(tmp_path))
    assert str(path) in str(error.value) and problem in str(error.value)


def test_home_defaults_to_the_home_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    settings.save_personal({"pbs": {"directives": ["-W group_list=g3"]}})
    assert (tmp_path / ".emu" / "settings.json").exists()


# ---- derived values ----

def test_default_input_dir(tmp_path):
    site = settings.load_site(_install(tmp_path, SITE))
    assert settings.default_input_dir("v4r4-llc90-flux", site) == \
        "/nobackup/me/emu_inputs/v4r4-llc90-flux"
    # A development checkout (no site settings): today's default
    assert settings.default_input_dir("v4r4-llc90-flux", None, cwd="/work") == \
        "/work/emu_input_dir"


def test_pbs_directives_system_then_personal_without_duplicates(tmp_path):
    site = settings.load_site(_install(tmp_path, SITE))
    personal = {"pbs": {"directives": ["-W group_list=g26113", "-q long"]}}
    assert settings.pbs_directives(site, personal) == [
        "-l select=1:ncpus=40:model=cas_ait", "-q long", "-W group_list=g26113"]
    assert settings.pbs_directives(None, {}) == []
    assert settings.pbs_directives(site, {}) == SITE["batch"]["directives"]
