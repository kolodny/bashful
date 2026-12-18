# bashful

Saves what each stage of an agent's pipeline wrote, so `build | grep error | head`
still leaves you the full build output, not just the lines that made it
through. Also covers each command in `a && b`, subshells and `$(...)`.

While a command runs, a program whose output hasn't reached you is named on
stderr 2 s after it wrote, along with any others that wrote in those 2 s, each
with when it last wrote (at most 3 lines, each program once):

```
[bashful] 0.1s: 1-cat wrote 2232 bytes (300 lines), 2.8s: 2-grep wrote 123 bytes (10 lines); saved to $BASHFUL_ROOT/<run>/
```

When a command that started a second process ends, stderr names any program
before the last that exited nonzero, and the folder if no line named it yet and
one of those or, for a command of 2 s or more, any program wrote more than
reached you:

```
[bashful] Each part (make, grep, ... 3 more, head) saved to $BASHFUL_ROOT/<run>/. 2-grep exited 1.
```

Lines go first while nothing was written yet. For this, output passes through
bashful, except on a terminal, where no program is named while it runs and any
command of 2 s or more names the folder.

Runs are numbered `1/`, `2/`, …. `0-index.txt` lists each part with its exit code, line and
byte counts, pid and command (with strace, also where stdin, stdout and stderr pointed), and
the shell's pid. Each part's output is in
`<part>.out` and `<part>.err`, written live. Past 100 MB, the last 100 MB goes to
`<part>.tail.out` or `.tail.err`; until the command ends, a full tail file is
written in a loop, so its start is not the oldest output. Commands that run a
single process leave nothing.

## Install

**Claude Code**

```bash
claude plugin marketplace add kolodny/bashful
claude plugin install bashful@bashful
```

**pi**

```bash
pi install git:github.com/kolodny/bashful
```

**Codex**: clone the repo, then add to `~/.codex/config.toml` with the clone's
absolute path:

```bash
git clone https://github.com/kolodny/bashful ~/bashful
```

```toml
[shell_environment_policy.set]
ZDOTDIR = "/home/you/bashful/harnesses/codex/zsh"
BASH_ENV = "/home/you/bashful/harnesses/codex/bash_env"
```

Runs are saved in a `.bashful` folder if there is one in the command's folder or above,
up to the repository's top (lines then give its path from there, as `../.bashful/<run>/`);
else in the temp folder: Claude's session folder (`$BASHFUL_ROOT` in
its commands; the first line after the conversation starts, resumes or compacts shows its value), `bashful/pi/` and `bashful/codex/`. Each run saves at most 1 GB. Once a folder passes 1 GB, the
oldest runs are deleted.

## Testing

Run the test suite with:

```sh
python3 -m unittest
```

## Limits

- Needs `python3` 3.6+, and `strace` for the full report. Without strace
  (macOS, Codex's sandbox) it misses builtins, programs run by path, and
  folders added to `PATH` during the command, and programs see a pipe instead
  of a terminal.
- When it can't save (e.g. a read-only temp folder), it runs the command as
  is, silently. Set `BASHFUL_DEBUG=1` to print why.
- Output of background processes after the command ends isn't saved.
- Windows: tested with Git Bash and native Windows Python; the folder stays
  empty until the command ends.
- Codex: needs zsh or bash as your login shell; overrides any `ZDOTDIR` or
  `BASH_ENV` you export.
