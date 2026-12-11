# emu: Python tools for EMU

`emu` is the Python package for the ECCO Modeling Utilities (EMU). So far
it installs EMU for the users of a system, downloads EMU's input files
and runs the Sampling Tool:

    emu setup           install EMU once for every user of the system (or update it)
    emu inputs fetch    download input files, resuming and verifying md5s
    emu inputs status   show how far a download has got (changes nothing)
    emu run samp        run the Sampling Tool (samp), recording the answers

Every command asks for what it needs when run in a terminal (guided
mode) and shows the equivalent command with options, which can be used
in scripts and batch jobs.

It is an optional alternative to the input download in `emu_setup.sh` /
`emu_input_install.sh`, which are unchanged. It produces the same
`emu_input_dir` layout, so an input directory from either one works with
EMU 1.2a. It can also take over a directory that the 1.2a installer
started or finished: files already in place are md5-checked and kept,
and only what is missing or wrong is downloaded.

What it adds over the 1.2a installer:

- Downloads only the files the tools you use need (`--tools samp,budg`),
  or everything (`--all`, about 1.1 TB).
- Checks every file against the md5 in EMU's inventory
  (`emu/misc_build_inventory.emu_input_dir.txt`).
- Resumes partial downloads after an interruption, a dropped connection
  or Ctrl-C. Running the same command again carries on.
- Retries failed transfers, and lists the files that still fail.
- Shows progress, rate and estimated time left, also from another
  terminal with `emu inputs status`.

## Requirements and installation

Python 3.9 or later. Nothing else: the package uses only the Python
standard library, and needs neither `pip` nor a virtual environment.

### Installing for everyone (the maintainer)

EMU is installed once per system, by whoever maintains it there, from an
ECCO-EIS git checkout:

    git clone https://github.com/ECCO-GROUP/ECCO-EIS.git
    cd ECCO-EIS && git checkout phase1
    python/bin/emu setup

(`python/bin/emu` runs `emu` straight from the checkout with the
`python3` on your `PATH`; set `EMU_PYTHON` to use another one.)

`emu setup` asks:

1. the **install directory**, e.g. `/nobackup/<you>/emu` (every user runs
   EMU from here);
2. the **directory for input files**, e.g. `/nobackup/<you>/emu_inputs`;
   each release gets its own subdirectory
   (`emu_inputs/v4r4-llc90-flux/`);
3. the **batch system** (PBS, or none) and, for PBS, the `#PBS` lines
   every user's jobs get (system settings such as
   `-l select=1:ncpus=40:model=cas_ait` and `-q long`; personal ones such
   as `-W group_list=...` are asked of each user later), the default
   walltime, and the **front end** compute nodes reach the internet
   through (`pfe` at NAS). PBS and `pfe` are suggested when the host has
   `qsub` and NAS's `/etc/ballastrc`.

Each location is checked as you enter it (write access, free space and,
on Lustre, your quota), and you can choose another. Before installing,
it shows the full command that does the same without questions
(`emu setup --prefix ... --inputs-root ... --yes`). It then:

- copies the checkout's last commit into `<install dir>/ECCO-EIS/` (a
  checkout with uncommitted changes is refused unless `--allow-dirty`:
  the record would not identify the code);
- writes the `emu` command, `<install dir>/bin/emu`, and the site
  settings, `<install dir>/site.json`;
- makes the install readable by all and lists any parent directory that
  still keeps other users out, with the `chmod o+x` that fixes it;
- adds a line to `<install dir>/install_record.txt`: date and time, who
  installed, host, EMU version (e.g. `v1.2a-ref-29-g7ec5142`), releases,
  paths and Python version.

To update, `git pull` the checkout and run `emu setup` again with the
same install directory: the site settings are kept (shown, and changed
only if you say so), the new copy replaces the old one only once it is
complete, and a new record line is added. It warns if a fetch may be
running from the install.

### Using it (every user)

Add the install's `bin` directory to your `PATH`, e.g. in `~/.bashrc` or
`~/.cshrc`:

    export PATH=/nobackup/<maintainer>/emu/bin:$PATH        # bash
    setenv PATH /nobackup/<maintainer>/emu/bin:$PATH        # csh/tcsh

`emu --version` names the EMU version and where it is installed. EMU
writes nothing to your home directory except two personal files, and
only when you agree: `~/.emu_cred` (your ECCO Drive credentials, below)
and `~/.emu/settings.json` (your own `#PBS` lines, e.g. your group).

The input directory belongs to the maintainer, who fetches the inputs
(other users can read them). If you can't write to it, `emu inputs fetch`
says whom to ask; you can also fetch into a directory of your own with
`--dir`.

### Working from a checkout (developers)

`python/bin/emu` runs `emu` from the checkout without installing it
(or `pip install -e ./python` into a virtual environment). Without an
install there is no default input directory (give `--dir`) and no batch
choice; otherwise it works the same.

## Credentials

Downloads from ECCO Drive (`https://ecco.jpl.nasa.gov/drive/`) need your
Earthdata username and your **ECCO Drive WebDAV password**. The WebDAV
password is not your Earthdata password; log in at
https://ecco.jpl.nasa.gov/drive/ to see it. It is a download-only
password.

`emu inputs fetch` takes them from, in order:

1. `--user` and `--password`,
2. the environment variables `EMU_EARTHDATA_USER` and `EMU_WEBDAV_PASSWORD`,
3. the file `~/.emu_cred`, if you have one (below),
4. a prompt, if you are at a terminal. The password is shown as you type
   it, so you can check it.

`~/.emu_cred` holds the two values in tcsh or sh form, and must be
readable only by you (`emu` refuses it otherwise):

    setenv EMU_EARTHDATA_USER <Earthdata username>
    setenv EMU_WEBDAV_PASSWORD <ECCO Drive WebDAV password>

(or `export EMU_EARTHDATA_USER=...` lines), then `chmod 600 ~/.emu_cred`.
You don't have to write it by hand: when you type the credentials in
guided mode and ECCO Drive accepts them, `emu` offers to save them there
(only if you have no `~/.emu_cred` yet; an existing file is never
changed).
The same file can be read by your shell with `source ~/.emu_cred` (tcsh).

With no terminal (under `nohup`, in a batch job, or with input from a
file) there is nobody to answer the prompt, so use `~/.emu_cred`, options
or environment variables. The credentials are checked with one request
before any download starts. `emu` itself never writes them anywhere.

`--verify-only` and `emu inputs status` need no credentials.

### Certificates

Some Pythons check server certificates against their own list of
certificate authorities (CAs) rather than the operating system's, and
that list may not verify ecco.jpl.nasa.gov. (At NAS, the pkgsrc Python on
the front ends fails with `CERTIFICATE_VERIFY_FAILED`, while `wget`
works.) When that happens, `emu inputs fetch` tries the system CA lists
(`/etc/pki/tls/certs/ca-bundle.crt`, `/etc/ssl/certs/ca-certificates.crt`
or `/etc/ssl/ca-bundle.pem`) and says which one it uses. Certificates are
always checked. If you set `SSL_CERT_FILE` or `SSL_CERT_DIR` yourself,
`emu` uses only that.

## Downloading: `emu inputs fetch`

### Guided mode

Run `emu inputs fetch` in a terminal with no options and it asks for the
input directory and the tools you will use, showing how much each tool
adds to the download:

    $ emu inputs fetch

    EMU input download (release v4r4-llc90-flux)

    Directory for EMU input files (emu_input_dir)?
      [default: /home/me/emu_input_dir] >

    Which EMU tools will you use? Files each needs (always included: ... GB):
      1) samp  Sampling             +... GB
      2) fgrd  Forward Gradient     +... GB
      ...
      0) all tools                  ... GB
    Enter numbers separated by commas (e.g. 1,6) >

It then asks for credentials, prints the equivalent command (use it to
run the same download again), estimates how long the download will take,
and asks before it starts. A download longer than about 30 minutes is
offered a `screen` session, so it keeps going after you log off (next
section).

### Long downloads: screen

A download in a plain terminal stops when you log off or lose the
connection. A full download takes about 3–4 hours, so for anything long
guided mode asks:

    Still to download: 1,121.0 GB, about 3 h 54 min at 80 MB/s.
    In this terminal it stops if you log off or lose the connection.
      1) Start it in a screen session (recommended): you can log off and come back
      2) Start it here, in this terminal
      0) Don't start now
    Choice [1] >

With 1 (or Enter), the download starts in a `screen` session called
`emu_fetch` (`emu_fetch_2`, ... if that name is taken), with the live
progress line, and these instructions above it (also written to
`fetch_progress.log`):

    To leave it running and log off:  press Ctrl-A, then d
    To come back later:               log in to pfe25, then  screen -r emu_fetch
    To check progress from anywhere:  emu inputs status --dir ...

1. **Leave it running:** press Ctrl-A, let go, then d. You are back in
   your shell, and can log off.
2. **Come back:** the session lives only on the host where it started
   (named in the instructions). Log in to that host by name (at NAS,
   `ssh pfe25`, not `ssh pfe`, which may pick another front end), then
   `screen -r emu_fetch`. `screen -ls` lists your sessions.
3. **Check without reattaching:** `emu inputs status --dir ...` works
   from any host that sees the input directory.
4. **When it's done:** the session shows how the download ended (or, if
   it's not finished, the command to continue) and waits: press Enter to
   close it.

If the host reboots, the session is gone; run the same `emu inputs fetch`
again (in guided mode or with the printed command) and it carries on
where it stopped. If you started guided mode inside a `screen` or `tmux`
session already, it just asks before starting. Where `screen` isn't
installed, `tmux` is used (detach with Ctrl-B, then d; reattach with
`tmux attach -t emu_fetch`); with neither, guided mode shows a `nohup`
command instead.

The credentials are passed to the session in a temporary file readable
only by you, which the session deletes as it starts.

### Options

    emu inputs fetch --dir DIR (--tools TOOL[,TOOL...] | --all) [options]

| Option | Meaning |
|---|---|
| `--dir DIR` | input directory (`emu_input_dir`); created if missing. With an install made by `emu setup`, the default is `<inputs root>/<release>` |
| `--tools samp,trc` | only the files these tools need: `samp fgrd adj conv trc budg msim atrb` |
| `--all` | every input file (about 1.1 TB) |
| `--release NAME` | ECCO release (default and, for now, only: `v4r4-llc90-flux`) |
| `--jobs N` | downloads in progress at once (default 8) |
| `--tries N` | attempts per file before giving it up (default 5) |
| `--log-interval S` | seconds between lines in `fetch_progress.log` (default 60) |
| `--time-limit T` | stop cleanly after `T` (e.g. `23h30m`, `90m`, `45s`), as Ctrl-C does; run again to continue (below) |
| `--no-space-check` | start even if the space or quota check finds too little room |
| `--mode now\|batch` | download here (default), or write a batch job (install with a batch system) |
| `--pbs-directive L`, `--save-settings`, `--walltime`, `--script P`, `--submit`, `--no-submit` | batch job settings (see "As a PBS job") |
| `--verify-only` | re-check files already on disk; no download (below) |
| `--no-postprocess` | skip the Tracer Tool step after a `trc` fetch (below) |
| `--user`, `--password` | credentials (see above) |

Files that every tool needs are always included. A later run with more
tools only downloads the extra files, so you can start with
`--tools samp` and add tools when you need them.

Example:

    emu inputs fetch --dir /nobackup/me/emu_input_dir --tools samp,budg

### Checks before downloading

Before it starts, `emu inputs fetch` checks that it can write to the
input directory (by creating and removing a test file; if not, it names
the directory's owner) and that there is room for the files still to
fetch: free space and free file slots, and on Lustre your quota (`lfs
quota`). If there isn't, it stops with the numbers (exit status 2), or in
guided mode asks for another directory or lets you keep this one.
`--no-space-check` skips the space check; `--verify-only` needs only the
write check. Everything it writes (directories, inputs, logs, state) is
readable by other users, whatever your umask, so a shared input
directory works for everyone.

### Interrupting and resuming

Press Ctrl-C to stop. Files already finished are kept and recorded as
checked; files in progress keep their partial `.part` file. Run the same
command again to carry on: finished files are skipped without contacting
the server, and `.part` files are resumed from where they stopped.

Only one `emu inputs fetch` can work in a directory at a time; a second
one is refused. A lock left behind by a run that was killed on the same
computer is taken over with a warning. A lock from another computer is
refused, since `emu` cannot tell whether that run is still going. If you
are sure it is not, delete `.emu_fetch.lock` in the input directory.

To move a running download into the background, press Ctrl-Z and then
type `bg`. The progress line stops while the job is in the background
(and starts again after `fg`); `fetch_progress.log` and
`emu inputs status` keep working.

### Stopping at a set time: `--time-limit`

`--time-limit 23h30m` stops the download after 23.5 hours the same clean
way Ctrl-C does (finished files kept, partial ones as `.part`, the lock
released), says "Stopped at the time limit", and exits with status 1;
`emu inputs status` shows "Last fetch stopped at time limit". Run the same
command again to continue. It is meant for batch jobs: set it below the
job's walltime so the job ends on its own terms. If the run hasn't
stopped 10 minutes after the limit (e.g. a file read hangs on a stuck
filesystem), `emu` notes it in `fetch_progress.log`, releases the lock and
ends at once. Durations are `[N d][N h][N m][N s]` in that order, or
plain seconds. `--verify-only` takes it too.

### Tracer Tool post-processing

The Tracer Tool (`trc`) also needs `state_weekly_rev_time_227808`, a
directory of links to the weekly state files in reverse time order. As in
1.2a, it is built by running `reverseintime_all.sh` (from `scripts/`) in
`forcing/other/flux-forced/`. `emu inputs fetch --tools trc` (or `--all`)
does this after all the files it needs are in place, unless the directory
already exists. If the script fails, its partial output is moved to
`state_weekly_rev_time_227808.incomplete` and the next run tries again.
`--no-postprocess` skips this step.

### Checking files already on disk: `--verify-only`

    emu inputs fetch --dir DIR --all --verify-only

re-reads every selected file in DIR and compares its size and md5 with
the inventory. It does not use the network or need credentials, and it
changes no input files. It updates the record of checked files, so a
later `emu inputs fetch` downloads whatever was missing or wrong. Files
may be symlinks (for example, links into another input directory); their
targets are checked. Problems are listed and written to
`verify_failures.txt`. Checking all 1.1 TB takes a few hours.

## Watching progress: `emu inputs status`

    emu inputs status [--dir DIR] [--tools TOOL[,TOOL...]]

From any terminal, while a download runs or after it has stopped, this
shows how many files and bytes are in place and still to fetch, whether a
fetch (or `--verify-only` check) is running and its rate and estimated
time left, when the last fetch or check ran and how it ended, any failed
files, and any leftover `.part` files. It changes nothing. Without
`--tools` it counts all files of the release.

## Running on NASA NAS (Pleiades)

Compute nodes have no internet access, so download from a front end
(pfe20, pfe21, pfe22 or pfe25). The simplest way is guided mode on a
front end: run `emu inputs fetch` and choose the `screen` session (see
"Long downloads: screen" above); it costs no allocation. A full download
at NAS took 2 h 56 min (2026-12-04). Or choose the batch job (below).
To do it yourself instead, use `nohup`:

    export EMU_EARTHDATA_USER=myname
    export EMU_WEBDAV_PASSWORD=...
    nohup emu inputs fetch --dir /nobackup/$USER/emu_input_dir --all > fetch.out 2>&1 &

(in csh/tcsh, use `setenv` instead of `export`, and `>&` instead of
`> ... 2>&1`), or in a `screen` session:

    screen -S emu_fetch
    emu inputs fetch --dir /nobackup/$USER/emu_input_dir --all
    # Ctrl-A d to detach; later, on the same front end, `screen -r emu_fetch`
    # to reattach; `exit` to end the session when the download is done

Under `nohup` there is no terminal to ask for credentials, so keep them
in `~/.emu_cred` or set the two environment variables first. Follow
progress with `emu inputs status --dir ...` or
`tail -f /nobackup/$USER/emu_input_dir/fetch_progress.log`. If the front
end reboots or the run is killed, start the same command again.

### As a PBS job

With an install whose site has a batch system (`emu setup --batch pbs`),
guided `emu inputs fetch` offers "Run it as a batch job" next to the
screen session and "here". It then:

1. at NAS, notes that the job does no downloading itself: it holds a
   connection while the download runs on a front end, and a whole node is
   charged for the job's run time (a screen session on pfe costs nothing);
2. shows the site's `#PBS` lines (from `emu setup`) and any of your own
   saved in `~/.emu/settings.json`, asks for more (e.g.
   `-W group_list=g12345`), and offers to save them for later jobs;
3. asks for the walltime (default: the site's); the download stops
   cleanly 30 minutes before it (`--time-limit`), so the job ends on its
   own terms;
4. writes the job script to `<input dir>/batch/emu_fetch_<date>.pbs`
   (or a path you give), where the job's output also goes, and shows its
   `#PBS` lines and the download command it runs (the whole script is in
   the file);
5. submits it with `qsub` and prints the job ID, or prints the `qsub`
   command for later.

The job reads the credentials from `~/.emu_cred`; if you have none,
guided mode asks for them, checks them and offers to save the file first.
With a front end set (`--front-end pfe` in `emu setup`), the job runs the
download on a front end over `ssh`. NAS's balancer behind `ssh pfe` has
handed out front ends compute nodes can't reach, so the job tries the
balancer's choice, then the other front ends in `/etc/ballastrc`, and
logs the one it uses. If the download isn't finished when the job ends,
submit the same script again; it carries on where it stopped.

The same without questions:

    emu inputs fetch --all --mode batch --pbs-directive '-W group_list=g12345' \
        [--save-settings] [--walltime 24:00:00] [--script PATH] [--submit | --no-submit]

The job's output file shows how it ended (exit status 0: all files in
place; 1: not finished, submit again; 2: setup problem). If a job is
killed before it stops itself (e.g. by `qdel`), it can leave
`.emu_fetch.lock` behind, and a fetch on a different front end then
refuses to start. Once you are sure no fetch is running, delete
`.emu_fetch.lock` in the input directory.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | every selected file is in place and correct (and post-processing, if any, succeeded) |
| 1 | some files failed, were not attempted, or are wrong (`--verify-only`); or the run was interrupted; or post-processing failed. Run the command again to retry. |
| 2 | usage error, missing or rejected credentials, server not reachable, or another fetch holds the directory |

## Files written in the input directory

Besides the input files themselves, `emu inputs fetch` writes:

| File | Contents |
|---|---|
| `.emu_fetch_state` | record of files checked against their md5 (one JSON line each) |
| `.emu_fetch.lock` | present while a fetch or check is running (its process ID and host) |
| `.emu_fetch_progress.json` | latest progress snapshot, read by `emu inputs status` |
| `fetch_progress.log` | a progress line every `--log-interval` seconds, and a final summary |
| `fetch_failures.txt` | files that failed in the last fetch, and why (removed after a clean run) |
| `verify_failures.txt` | problems found by the last `--verify-only` check (removed after a clean check) |
| `postprocess.log` | output of `reverseintime_all.sh` for the Tracer Tool |
| `batch/` | batch job scripts written by guided fetch, and their PBS output |
| `<file>.part` | partly downloaded file, resumed by the next run |
| `<file>.bad` | a file that was already there but had the wrong size or md5, moved aside before downloading it again; delete it when no longer needed |

Leave the first three alone while a fetch is running. Deleting
`.emu_fetch_state` is safe when no fetch is running: the next run then
md5-checks every file already on disk again, which takes longer but
downloads nothing that is already correct.

## Running a tool: `emu run samp`

`emu run samp` runs EMU's Sampling Tool in the current directory, as
`emu.sh` option 1 does in 1.2a. It asks samp's own 1.2a questions (the
same texts, and `samp.x`'s own prompts), runs EMU's programs with the
Singularity tools image, and leaves the same run directory
`emu_samp_<...>/` with `output/` and `temp/`. Its results are
byte-identical to 1.2a's. The 1.2a scripts (`emu.sh`, `emu_samp.sh`)
are unchanged and still work. The other tools follow in later versions.

EMU's programs run in the container and print the container's paths
(e.g. `State will be sampled from : /inside_alt`). Before each program,
`emu run` prints a line saying which directories these are, e.g.
`(In the container, /inside_out is /home/me/samp_runs and /inside_alt
is /.../emu_input_dir/emu_ref/diags)`; a batch job's log shows the same
line. `samp.info` in `output/` names the real directory, as in 1.2a.

### Requirements

An install made by `emu setup` with the Singularity runner and the split
images (`singularity/sif_create_README`):

    emu setup --runner singularity --mitgcm-image /path/emu_mitgcm.sif \
              --tools-image /path/emu_tools.sif ...

Each image's labels are checked when it is set and again when a run
starts (`org.ecco.emu.image` must be `tools` for the tools image, and
`org.ecco.emu.release` must name the release). The input files samp
needs (`emu inputs fetch --tools samp`) must be in the input directory.
Without an install (a checkout's `python/bin/emu`), `emu run` refuses to
start.

### Options

    emu run samp [--answers FILE] [--input-dir DIR]
                 [--scheduler direct|pbs] [--walltime HH:MM:SS] [--no-submit]
                 [--pbs-directive LINE ...] [--save-settings]

| Option | Meaning |
|---|---|
| `--answers FILE` | replay the answers in FILE (e.g. an earlier run's `emu_answers.txt`) instead of asking |
| `--input-dir DIR` | the EMU input directory (default: the install's `<inputs root>/<release>`). A relative path is made absolute; otherwise it is used as given (links are not resolved), as 1.2a uses the path it is given |
| `--scheduler direct` | run the calculation now, here (the default) |
| `--scheduler pbs` | run the calculation as a PBS job (an install with `--batch pbs`). The job script is `<run dir>/temp/pbs_samp.sh`; it ends up in `output/` |
| `--walltime HH:MM:SS` | pbs: the job's walltime (default: yours in `~/.emu/settings.json`, else the site's) |
| `--no-submit` | pbs: only write the job script, and print the `qsub` command |
| `--pbs-directive LINE` | pbs: a `#PBS` line of your own, e.g. `'-W group_list=g12345'` (repeatable). Added to the site's lines; asked for at a terminal when not given |
| `--save-settings` | pbs: keep the `--pbs-directive` lines in `~/.emu/settings.json` |

The pbs options without `--scheduler pbs` are refused rather than
ignored.

### Answers files

Every run records the answers it was given in
`<run dir>/temp/emu_answers.txt`. If the run fails before that, the
answers so far are saved as `emu_answers.txt.partial` (in the run's
`temp/` if it exists, else in the current directory). The file starts
with a header, then one answer per line, in the order asked:

    # emu answers v1 tool=samp emu=0.1.0 release=v4r4-llc90-flux
    1
    ...

`emu run samp --answers FILE` replays it without asking, echoing each
answer after its question. Limits:

- a file for another tool or release, or without the header, is refused;
  one from another emu version is used, with a warning;
- answers are replayed literally: unlike bash's `read` in 1.2a,
  backslashes are not processed (only leading and trailing blanks of
  bash-style answers are trimmed);
- an answer the tool rejects is asked again with the file's next line,
  as at a terminal; a file that runs out stops the run (exit 1);
- the `#PBS` lines asked for with `--scheduler pbs` are not samp's
  questions and are not recorded; give them with `--pbs-directive`.

`python/emu/tools/answers/samp_example1.txt` holds the answers of EMU's
samp reference example 1 (`misc_test_indiv.sh 1`); replaying it
reproduces that example's output.

### Where it runs

As `emu.sh`, `emu run` takes `emu.lock` in the current directory
(contents "Sampling Tool") and refuses to start if another EMU run
holds it, printing the same message as `emu.sh`; the lock is removed
when the run ends, also after an error or Ctrl-C. It refuses to run in
EMU's install directory (or anything under it), in the input directory,
or in the images' directory. All checks are made before anything is
asked or written.

### Exit codes

| Code | Meaning |
|---|---|
| 0 | the run finished (with `--scheduler pbs`: the job was submitted, or its script written) |
| 1 | the tool stopped (e.g. a rejected input), the answers ran out, the calculation failed, or the run was interrupted |
| 2 | no install or runner, a missing or wrong image, a refused directory, the lock held, a bad answers file header, a bad option, or `qsub` failed |

## For developers

The tests use a local fake ECCO Drive server and never contact the real
one:

    python3 -m venv /path/to/venv && /path/to/venv/bin/pip install -e './python[dev]'
    /path/to/venv/bin/python -m pytest python/tests
