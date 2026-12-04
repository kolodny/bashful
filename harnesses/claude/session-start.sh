#!/bin/sh
# Claude pastes CLAUDE_ENV_FILE into each Bash tool command's script, after
# sourcing its shell snapshot and before the command. The line added here
# re-runs that script under bashful. Must print nothing: hook output goes to Claude.
q() { printf '%s' "$1" | sed "s/'/'\\\\''/g"; }
root=$(q "$CLAUDE_PLUGIN_ROOT")
# A resume or plugin update keeps the session's file. Drop earlier copies' lines:
# the first one sourced wins, so an old copy would keep running.
if [ -f "$CLAUDE_ENV_FILE" ]; then
  kept=$(grep -v -e '^__bashful_root=' -e '^BASHFUL_ROOT=' -e '^BASHFUL_STARTED=' "$CLAUDE_ENV_FILE")
  [ -n "$kept" ] && printf '%s\n' "$kept" > "$CLAUDE_ENV_FILE" || : > "$CLAUDE_ENV_FILE"
fi
# Runs go next to the session's scratchpad (hook input since Claude Code 2.1.257).
dir=$(python3 -I -c '
import json, os, sys
d = json.load(sys.stdin).get("scratchpad_dir")
d and sys.stdout.write(os.path.dirname(d.rstrip("/")))' 2>/dev/null)
# Changes on every start, resume, clear and compact: the next folder line then shows BASHFUL_ROOT's value.
printf "%s\n" "BASHFUL_STARTED=$(date +%s)-$$; export BASHFUL_STARTED" >> "$CLAUDE_ENV_FILE"
[ -n "$dir" ] && printf "%s\n" "BASHFUL_ROOT='$(q "$dir")/bashful'; export BASHFUL_ROOT" >> "$CLAUDE_ENV_FILE"
# Naming BASH_EXECUTION_STRING here keeps Claude on Windows from handing the
# command to a Git Bash started ahead, whose own script that variable would hold.
printf "%s\n" "__bashful_root='$root'; . \"\$__bashful_root/harnesses/claude/env-file.sh\"; unset __bashful_root   # reads BASH_EXECUTION_STRING" >> "$CLAUDE_ENV_FILE"
