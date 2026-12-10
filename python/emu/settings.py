"""Site and personal settings.

Site settings belong to an EMU install and apply to everyone using it:
`<EMU_HOME>/site.json`, written by `emu setup` (EMU_HOME is set by the
install's `bin/emu`). A development checkout has no EMU_HOME and no site
settings, and works as before.

    {"inputs_root": "/nobackup/me/emu_inputs",
     "python": "/usr/bin/python3",
     "batch": {"system": "pbs",
               "directives": ["-l select=1:ncpus=40:model=cas_ait", "-q long"],
               "walltime": "24:00:00",
               "front_end": "pfe"},
     "runner": "singularity",
     "images": {"mitgcm": "/sif/emu-mitgcm.sif", "tools": "/sif/emu-tools.sif"}}

`runner` and `images` are needed only to run EMU's tools (`emu run`); a
download-only install has neither.

Personal settings are each user's own, in `~/.emu/settings.json`
(directory mode 700, file mode 600), written only with their OK:

    {"pbs": {"directives": ["-W group_list=g26113"]}}

Unknown keys are kept and ignored, so an older EMU can read a file a
newer one wrote.
"""

import json
import os
import re

SITE_FILE = "site.json"
PERSONAL_DIR = ".emu"
PERSONAL_FILE = "settings.json"

BATCH_SYSTEMS = ("pbs", "none")
RUNNERS = ("singularity",)
IMAGE_KINDS = ("mitgcm", "tools")
# HH:MM:SS; \Z, not $, so a trailing newline is not accepted
WALLTIME = re.compile(r"^\d+:\d\d:\d\d\Z")


class SettingsError(Exception):
    """A settings file is missing, unreadable or malformed."""


class Site:
    """The site settings of an install."""

    def __init__(self, path, inputs_root, python=None, batch_system="none", directives=(),
                 walltime=None, front_end=None, runner=None, mitgcm_image=None,
                 tools_image=None):
        self.path = path
        self.inputs_root = inputs_root
        self.python = python
        self.batch_system = batch_system
        self.directives = list(directives)
        self.walltime = walltime
        self.front_end = front_end
        self.runner = runner
        self.mitgcm_image = mitgcm_image
        self.tools_image = tools_image


def _read_json_object(path):
    """The JSON object in path; SettingsError naming the file otherwise."""
    try:
        with open(path) as f:
            data = json.load(f)
    except json.JSONDecodeError as error:
        raise SettingsError(f"{path} is not valid JSON: {error}") from None
    except OSError as error:
        raise SettingsError(f"Can't read {path}: {error.strerror}") from None
    if not isinstance(data, dict):
        raise SettingsError(f"{path} must be a JSON object ({{...}})")
    return data


def _string_list(value):
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def load_site(environ=None):
    """The install's Site settings, or None in a development checkout
    (no EMU_HOME). A missing or malformed site.json is a SettingsError.
    """
    environ = os.environ if environ is None else environ
    home = environ.get("EMU_HOME")
    if not home:
        return None
    path = os.path.join(home, SITE_FILE)
    if not os.path.exists(path):
        raise SettingsError(f"EMU_HOME is {home}, but it has no {SITE_FILE} ({path}); "
                            "run `emu setup` there")
    return parse_site(_read_json_object(path), path)


def parse_site(data, path):
    """Check site settings (a dict, as in site.json) and return a Site;
    a SettingsError names path and the key at fault.
    """
    def bad(key, what):
        return SettingsError(f"{path}: {key} {what}")

    # inputs_root: required absolute path
    root = data.get("inputs_root")
    if not isinstance(root, str) or not root:
        raise bad("inputs_root", "must be given as a path (text)")
    if not os.path.isabs(root):
        raise bad("inputs_root", f"must be an absolute path, not {root!r}")

    # python: optional path
    python = data.get("python")
    if python is not None and not isinstance(python, str):
        raise bad("python", "must be a path (text)")

    # batch: optional section; system, directives, walltime, front_end
    batch = data.get("batch", {"system": "none"})
    if not isinstance(batch, dict):
        raise bad("batch", "must be a JSON object ({...})")
    system = batch.get("system", "none")
    if system not in BATCH_SYSTEMS:
        raise bad("batch.system", f"must be one of {', '.join(BATCH_SYSTEMS)}, not {system!r}")
    directives = batch.get("directives", [])
    if not _string_list(directives) or any("\n" in d or "\r" in d for d in directives):
        raise bad("batch.directives", 'must be a list of one-line entries, e.g. ["-q long"]')
    walltime = batch.get("walltime")
    if walltime is not None and not (isinstance(walltime, str) and WALLTIME.match(walltime)):
        raise bad("batch.walltime", f"must be HH:MM:SS, not {walltime!r}")
    front_end = batch.get("front_end")
    if front_end is not None and not (isinstance(front_end, str)
                                      and re.fullmatch(r"[A-Za-z0-9._-]+", front_end)):
        raise bad("batch.front_end", f"must be a host name (letters, digits, . _ -), "
                                     f"not {front_end!r}")

    # runner: optional; how EMU's programs are run (only singularity so far)
    runner = data.get("runner")
    if runner is not None and runner not in RUNNERS:
        raise bad("runner", f"must be one of {', '.join(RUNNERS)}, not {runner!r}")

    # images: optional section; each image an absolute path
    images = data.get("images", {})
    if not isinstance(images, dict):
        raise bad("images", "must be a JSON object ({...})")
    for kind in IMAGE_KINDS:
        image = images.get(kind)
        if image is None:
            continue
        if not isinstance(image, str) or not image:
            raise bad(f"images.{kind}", "must be given as a path (text)")
        if not os.path.isabs(image):
            raise bad(f"images.{kind}", f"must be an absolute path, not {image!r}")

    return Site(path, root, python=python, batch_system=system, directives=directives,
                walltime=walltime, front_end=front_end, runner=runner,
                mitgcm_image=images.get("mitgcm"), tools_image=images.get("tools"))


def personal_path(home=None):
    """Where this user's personal settings live."""
    home = home or os.path.expanduser("~")
    return os.path.join(home, PERSONAL_DIR, PERSONAL_FILE)


def load_personal(home=None):
    """This user's personal settings ({} if they have none)."""
    path = personal_path(home)
    if not os.path.exists(path):
        return {}
    data = _read_json_object(path)

    # pbs: optional section with a list of extra #PBS lines
    pbs = data.get("pbs", {})
    if not isinstance(pbs, dict):
        raise SettingsError(f"{path}: pbs must be a JSON object ({{...}})")
    if not _string_list(pbs.get("directives", [])) or \
            any("\n" in d for d in pbs.get("directives", [])):
        raise SettingsError(f'{path}: pbs.directives must be a list of lines, '
                            'e.g. ["-W group_list=g12345"]')
    return data


def save_personal(updates, home=None):
    """Merge updates (top-level sections) into this user's personal
    settings and write them, private to the user.
    """
    path = personal_path(home)
    directory = os.path.dirname(path)
    if os.path.exists(directory) and not os.path.isdir(directory):
        raise SettingsError(f"{directory} exists and is not a directory; can't keep "
                            "settings in ~/.emu")

    # The directory: created (or tightened) to mode 700
    os.makedirs(directory, mode=0o700, exist_ok=True)
    os.chmod(directory, 0o700)

    # Existing sections not in updates are kept
    data = load_personal(home)
    data.update(updates)

    # Write a new private file, then rename it into place
    tmp = path + f".tmp.{os.getpid()}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f, indent=2)
        f.write("\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def default_input_dir(release_name, site, cwd=None):
    """The default input directory: <inputs_root>/<release> for an
    install, else ./emu_input_dir (the development-checkout default).
    """
    if site is not None:
        return os.path.join(site.inputs_root, release_name)
    return os.path.join(cwd or os.getcwd(), "emu_input_dir")


def pbs_directives(site, personal):
    """The #PBS lines for a batch job: the site's, then the user's own,
    each once.
    """
    lines = list(site.directives) if site is not None else []
    for line in personal.get("pbs", {}).get("directives", []):
        if line not in lines:
            lines.append(line)
    return lines
