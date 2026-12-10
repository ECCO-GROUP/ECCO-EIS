"""Tests of the moves helper (emu.run.files), the port of 1.2a's
emu/misc_move_files.sh: regular files moved, a symlink's target copied
and the link relinked to ./<basename>, links that can't be resolved on
the host reported (and, as in 1.2a, left where they are), and the bash
snippet giving the same tree as the Python function and as 1.2a's
script itself.
"""

import os
import subprocess
from pathlib import Path

import pytest

from emu.run import files

# 1.2a's script, run as the reference (with bash -e, as its #! line says)
MISC_MOVE_FILES = Path(__file__).resolve().parents[2] / "emu" / "misc_move_files.sh"


def tree(root):
    """The tree under root: {relative path: ('file', bytes) | ('link', target)}."""
    # Walk without following links; record files' contents, links' targets
    out = {}
    root = Path(root)
    for dirpath, dirnames, filenames in os.walk(root):
        for name in dirnames + filenames:
            path = Path(dirpath) / name
            rel = str(path.relative_to(root))
            if path.is_symlink():
                out[rel] = ("link", os.readlink(path))
            elif path.is_file():
                out[rel] = ("file", path.read_bytes())
            else:
                out[rel] = ("dir", None)
    return out


def make_case(root, outside):
    """A run-parent-like tree: src/ with regular masks, links to masks
    (relative, absolute, same basename), a dangling link, other files;
    outside/ holds the absolute link's target (shared by all copies).
    """
    # Source files: masks, one non-matching file, a hidden match
    src = root / "src"
    (root / "store").mkdir(parents=True)
    (root / "dest").mkdir()
    src.mkdir()
    (src / "objf_1_mask_C").write_bytes(b"C1")
    (src / "objf_2_mask_S").write_bytes(b"S2")
    (src / "objf_mask_T").write_bytes(b"T")
    (src / ".hidden_mask_C").write_bytes(b"H")
    # A relative link (resolved from src, as 1.2a's cd does)
    (root / "store" / "mymask").write_bytes(b"user mask")
    os.symlink("../store/mymask", src / "objf_3_mask_C")
    # An absolute link to a file outside the tree
    os.symlink(str(outside / "absmask"), src / "objf_4_mask_W")
    # A link with the same basename as its target
    (root / "store" / "objf_5_mask_C").write_bytes(b"same name")
    os.symlink("../store/objf_5_mask_C", src / "objf_5_mask_C")
    # A link whose target isn't on this host (a container path)
    os.symlink("/inside_out/nowhere/mask", src / "objf_6_mask_C")
    return src


@pytest.fixture
def outside(tmp_path):
    """A directory outside the cases, holding an absolute link's target."""
    out = tmp_path / "outside"
    out.mkdir()
    (out / "absmask").write_bytes(b"absolute")
    return out


PATTERNS = ("*mask_C", "*mask_S", "*mask_W")


def run_python(root):
    """Move src/'s masks into dest/temp with the Python function."""
    # As emu_samp.sh does: one call per pattern
    reported = []
    for pattern in PATTERNS:
        reported += files.move_files(root / "src", root / "dest" / "temp", pattern)
    return reported


def run_bash(script_text, cwd):
    """Run a bash text in cwd; returns the completed process."""
    return subprocess.run(["bash", "-c", script_text], cwd=str(cwd),
                          capture_output=True, text=True)


def test_regular_file_moved(tmp_path):
    # A regular file goes to the destination (created), others stay
    src = tmp_path / "src"
    src.mkdir()
    (src / "a_mask_C").write_bytes(b"x")
    (src / "keep").write_bytes(b"k")
    assert files.move_files(src, tmp_path / "d", "*mask_C") == []
    assert (tmp_path / "d" / "a_mask_C").read_bytes() == b"x"
    assert not (src / "a_mask_C").exists()
    assert (src / "keep").exists()


def test_regular_file_replaces_existing(tmp_path):
    # mv -f: an existing file of the same name is replaced
    src = tmp_path / "src"
    dest = tmp_path / "dest"
    src.mkdir()
    dest.mkdir()
    (src / "a_mask_C").write_bytes(b"new")
    (dest / "a_mask_C").write_bytes(b"old")
    files.move_files(src, dest, "*mask_C")
    assert (dest / "a_mask_C").read_bytes() == b"new"


def test_relative_symlink_target_copied_and_relinked(tmp_path):
    # The target is copied in, the link moved and pointed at ./<basename>
    root = tmp_path
    (root / "store").mkdir()
    (root / "store" / "mymask").write_bytes(b"user mask")
    src = root / "src"
    src.mkdir()
    os.symlink("../store/mymask", src / "objf_1_mask_C")
    files.move_files(src, root / "dest", "*mask_C")
    dest = root / "dest"
    assert os.readlink(dest / "objf_1_mask_C") == "./mymask"
    assert (dest / "mymask").read_bytes() == b"user mask"
    assert not (dest / "mymask").is_symlink()
    assert not os.path.lexists(src / "objf_1_mask_C")
    # The original target is left alone
    assert (root / "store" / "mymask").read_bytes() == b"user mask"


def test_unresolvable_link_reported_and_left(tmp_path, capsys):
    # As 1.2a, a dangling link isn't moved; unlike it, it's reported
    src = tmp_path / "src"
    src.mkdir()
    os.symlink("/inside_out/nowhere/mask", src / "objf_6_mask_C")
    reported = files.move_files(src, tmp_path / "dest", "*mask_C")
    assert reported == [str(src / "objf_6_mask_C")]
    assert os.path.islink(src / "objf_6_mask_C")
    assert not os.path.lexists(tmp_path / "dest" / "objf_6_mask_C")
    err = capsys.readouterr().err
    assert err == files.unresolved_message("objf_6_mask_C", "/inside_out/nowhere/mask") + "\n"
    assert "objf_6_mask_C" in err and "/inside_out/nowhere/mask" in err


def test_no_match_is_nothing(tmp_path):
    # No file matching: nothing happens, except the destination is made
    src = tmp_path / "src"
    src.mkdir()
    assert files.move_files(src, tmp_path / "dest", "*mask_W") == []
    assert (tmp_path / "dest").is_dir()


def test_python_matches_1_2a_script(tmp_path, outside):
    # The Python function gives the same tree as misc_move_files.sh
    py_root = tmp_path / "py"
    ref_root = tmp_path / "ref"
    make_case(py_root, outside)
    make_case(ref_root, outside)
    run_python(py_root)
    for pattern in PATTERNS:
        proc = subprocess.run(["bash", "-e", str(MISC_MOVE_FILES), "src", "dest/temp", pattern],
                              cwd=str(ref_root), capture_output=True, text=True)
        assert proc.returncode == 0, proc.stderr
    assert tree(py_root) == tree(ref_root)
    # Sanity: the case covers what it should
    got = tree(py_root)
    assert got["dest/temp/objf_1_mask_C"] == ("file", b"C1")
    assert got["dest/temp/objf_3_mask_C"] == ("link", "./mymask")
    assert got["dest/temp/mymask"] == ("file", b"user mask")
    assert got["dest/temp/objf_4_mask_W"] == ("link", "./absmask")
    assert got["dest/temp/absmask"] == ("file", b"absolute")
    # 1.2a's oddity kept: same basename ends as a link to itself
    assert got["dest/temp/objf_5_mask_C"] == ("link", "./objf_5_mask_C")
    assert got["src/objf_6_mask_C"] == ("link", "/inside_out/nowhere/mask")
    assert got["src/.hidden_mask_C"] == ("file", b"H")
    assert got["src/objf_mask_T"] == ("file", b"T")


def test_bash_snippet_matches_python(tmp_path, outside):
    # The bash snippet gives the same tree and the same report
    py_root = tmp_path / "py"
    sh_root = tmp_path / "sh"
    make_case(py_root, outside)
    make_case(sh_root, outside)
    run_python(py_root)
    text = "\n".join(files.bash_snippet("src", "dest/temp", p) for p in PATTERNS)
    proc = run_bash(text, sh_root)
    assert proc.returncode == 0, proc.stderr
    assert tree(py_root) == tree(sh_root)
    assert proc.stderr == files.unresolved_message(
        "objf_6_mask_C", "/inside_out/nowhere/mask") + "\n"
    assert proc.stdout == ""


def test_bash_snippet_relative_to_cwd_and_quoted(tmp_path):
    # Paths with spaces work; relative paths are from the job's cwd
    root = tmp_path / "a dir"
    (root / "s s").mkdir(parents=True)
    (root / "s s" / "x_mask_C").write_bytes(b"x")
    proc = run_bash(files.bash_snippet("s s", "../a dir/t t", "*mask_C"), root)
    assert proc.returncode == 0, proc.stderr
    assert (root / "t t" / "x_mask_C").read_bytes() == b"x"


def test_bash_snippet_leaves_shell_state(tmp_path):
    # The snippet runs in a subshell: the job's cwd and variables are kept
    (tmp_path / "s").mkdir()
    text = ("src_dir=keep\n" + files.bash_snippet("s", "d", "*mask_C")
            + '\necho "$PWD $src_dir"')
    proc = run_bash(text, tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout == f"{tmp_path} keep\n"


def test_bash_snippet_fails_on_error(tmp_path):
    # A failing copy (a link to a directory) fails the snippet, as 1.2a
    # (bash -e) does; the Python function raises
    for name in ("py", "sh"):
        (tmp_path / name / "s").mkdir(parents=True)
        (tmp_path / name / "adir").mkdir()
        os.symlink("../adir", tmp_path / name / "s" / "x_mask_C")
    with pytest.raises(OSError):
        files.move_files(tmp_path / "py" / "s", tmp_path / "py" / "d", "*mask_C")
    proc = run_bash(files.bash_snippet("s", "d", "*mask_C") + "\necho after $?",
                    tmp_path / "sh")
    assert "after 1" in proc.stdout


def test_missing_destination_parent_fails(tmp_path):
    # As 1.2a (realpath needs all but the last component): an error
    (tmp_path / "py" / "s").mkdir(parents=True)
    (tmp_path / "sh" / "s").mkdir(parents=True)
    with pytest.raises(FileNotFoundError):
        files.move_files(tmp_path / "py" / "s", tmp_path / "py" / "no" / "d", "*mask_C")
    proc = run_bash(files.bash_snippet("s", "no/d", "*mask_C") + "\necho after $?",
                    tmp_path / "sh")
    assert "after 0" not in proc.stdout
    assert not (tmp_path / "sh" / "no").exists()
    ref = subprocess.run(["bash", "-e", str(MISC_MOVE_FILES), "s", "no/d", "*mask_C"],
                         cwd=str(tmp_path / "sh"), capture_output=True, text=True)
    assert ref.returncode != 0


def test_bash_snippet_passes_bash_n():
    # The rendered text is valid bash
    text = files.bash_snippet("./", "emu_samp_x/temp", "*mask_C")
    proc = subprocess.run(["bash", "-n"], input=text, capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr


@pytest.mark.parametrize("pattern", ["", "a b", "*;rm", "$(x)", "a/b", "'"])
def test_bad_patterns_refused(pattern, tmp_path):
    # Only plain glob patterns (they go unquoted into bash)
    with pytest.raises(ValueError):
        files.bash_snippet("s", "d", pattern)
    with pytest.raises(ValueError):
        files.move_files(tmp_path, tmp_path / "d", pattern)
