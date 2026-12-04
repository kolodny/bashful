# bashful

Saves what each stage of an agent's pipeline wrote, so `build | grep error | head`
still leaves you the full build output, not just the lines that made it
through. Also covers each command in `a && b`, subshells and `$(...)`. When a
command that started a second process ends, stderr names any program before the
last that exited nonzero, and the folder if one of those or, for a command of 2 s
or more, any program wrote more than reached you:

```
[bashful] Each part (make, grep, ... 3 more, head) saved to $BASHFUL_ROOT/<run>/. 2-grep exited 1.
```

If that holds before anything was written, the folder line goes first instead,
and only failed programs are named at the end. For this, output passes through
bashful, except on a terminal, where any command of 2 s or more names the folder.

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

Runs are saved in the temp folder: Claude's session folder (`$BASHFUL_ROOT` in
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
- Windows: tested with Git Bash and native Windows Python; the folder line
  still goes first, but the folder stays empty until the command ends.
- Codex: needs zsh or bash as your login shell; overrides any `ZDOTDIR` or
  `BASH_ENV` you export.
