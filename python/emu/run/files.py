"""The moves helper: a port of 1.2a's emu/misc_move_files.sh, as a Python
function (move_files, for here-steps) and an equivalent bash snippet
(bash_snippet, for job steps). Both give the same tree:

- the source and destination are resolved (realpath: every component
  but the last must exist) and the destination is made (mkdir -p);
- each non-hidden name in the source matching the glob pattern is taken
  in turn (from the source directory);
- a regular file is moved (mv -f);
- a symbolic link: its target (as written in the link, relative to the
  source directory) is copied into the destination (cp -f, following
  links), the link is moved there, and then pointed at ./<basename of
  the target>. As in 1.2a, a link with the same basename as its target
  thus ends as a link to itself;
- a link whose target doesn't exist on the host (e.g. a container path)
  is left where it is. 1.2a skips it silently; here it is also reported
  on stderr (unresolved_message), the only difference;
- any other failure (e.g. a link to a directory) is an error: the bash
  snippet exits nonzero (1.2a runs with bash -e), the function raises.
"""

import glob
import os
import re
import shlex
import shutil
import sys

# The glob patterns accepted (they go unquoted into bash, as in 1.2a)
_PATTERN = re.compile(r"[A-Za-z0-9_.*?\[\]-]+\Z")

# The report of a link that can't be resolved: these pieces around the
# link's name and its target (the same text from Python and bash)
_UNRESOLVED = ("Warning: ", " is a link to ", ", which does not exist here; not moved")

# umask 022, as misc_move_files.sh sets it, for copied files
_UMASK = 0o022


def unresolved_message(name, target):
    """The report of link `name` whose target `target` isn't on the host."""
    return _UNRESOLVED[0] + name + _UNRESOLVED[1] + target + _UNRESOLVED[2]


def _check_pattern(pattern):
    """Refuse anything but a plain glob pattern (no spaces, no '/', no shell)."""
    if not _PATTERN.match(pattern):
        raise ValueError(f"not a plain file pattern: {pattern!r}")


def _realpath(path):
    """realpath(1) without options: every component but the last must exist."""
    # Resolve, then require the parent of the result to be a directory
    resolved = os.path.realpath(path)
    if not os.path.isdir(os.path.dirname(resolved)):
        raise FileNotFoundError(f"realpath: {path}: No such file or directory")
    return resolved


def _copy(source, dest_dir):
    """cp -f source dest_dir/: content copied (following links); a new
    file gets the source's mode less the umask, an existing one keeps its own.
    """
    # The copy is named after the source's basename, written in place
    dest = os.path.join(dest_dir, os.path.basename(source))
    existed = os.path.exists(dest)
    shutil.copyfile(source, dest)
    # New files: the source's permission bits less umask 022
    if not existed:
        os.chmod(dest, os.stat(source).st_mode & 0o777 & ~_UMASK)


def move_files(src, dest, pattern):
    """Move the files of src matching pattern into dest, as
    misc_move_files.sh does (see the module doc). Relative paths are from
    the current directory. Returns the paths of the links left behind
    because their targets don't exist (each also reported on stderr).
    """
    _check_pattern(pattern)
    # Resolve both directories and make the destination
    src_dir = _realpath(src)
    dest_dir = _realpath(dest)
    os.makedirs(dest_dir, exist_ok=True)
    if not os.path.isdir(src_dir):
        raise FileNotFoundError(f"cd: {src}: No such file or directory")
    # The matching names, sorted (glob skips hidden names, as bash does)
    matches = sorted(glob.glob(os.path.join(glob.escape(src_dir), pattern)))
    left = []
    for path in matches:
        name = os.path.basename(path)
        # A name whose target doesn't exist: left (1.2a), and reported
        if not os.path.exists(path):
            if os.path.islink(path):
                print(unresolved_message(name, os.readlink(path)), file=sys.stderr)
                left.append(path)
            continue
        if os.path.islink(path):
            # A link: copy its target in, move the link, relink it
            target = os.readlink(path)
            _copy(os.path.join(src_dir, target), dest_dir)
            moved = os.path.join(dest_dir, name)
            shutil.move(path, moved)
            os.remove(moved)
            os.symlink("./" + os.path.basename(target), moved)
        else:
            # Anything else: moved, replacing a file of the same name
            shutil.move(path, os.path.join(dest_dir, name))
    return left


def bash_snippet(src, dest, pattern):
    """The bash text doing move_files(src, dest, pattern) in a job (in a
    subshell: the job's directory and variables are unchanged; it exits
    nonzero on an error). src and dest are relative to the job's directory.
    """
    _check_pattern(pattern)
    q = shlex.quote
    # The report's pieces, quoted for printf
    pre, mid, post = (q(piece) for piece in _UNRESOLVED)
    # misc_move_files.sh with quoting, plus the report of dangling links
    lines = [
        "( set -e; umask 022",
        f"  src_dir=$(realpath {q(src)}); dest_dir=$(realpath {q(dest)})",
        '  mkdir -p "$dest_dir"; cd "$src_dir"',
        f"  for file in ./{pattern}; do",
        '    if [ ! -e "$file" ]; then',
        '      if [ -L "$file" ]; then',
        f'        printf \'%s%s%s%s%s\\n\' {pre} "${{file#./}}" {mid} "$(readlink "$file")" {post} >&2',
        "      fi",
        "      continue",
        "    fi",
        '    if [ -L "$file" ]; then',
        '      target_path=$(readlink "$file")',
        '      cp -f "$target_path" "$dest_dir/"',
        '      mv -f "$file" "$dest_dir/"',
        '      ( cd "$dest_dir" && ln -sf ./"$(basename "$target_path")" ./"$(basename "$file")" )',
        "    else",
        '      mv -f "$file" "$dest_dir/"',
        "    fi",
        "  done )",
    ]
    return "\n".join(lines)
