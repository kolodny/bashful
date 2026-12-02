#!/bin/sh
# Claude pastes CLAUDE_ENV_FILE into each Bash tool command's script, after
# sourcing its shell snapshot and before the command. The line added here
# re-runs that script under bashful. Must print nothing: hook output goes to Claude.
q() { printf '%s' "$1" | sed "s/'/'\\\\''/g"; }
root=$(q "$CLAUDE_PLUGIN_ROOT")
# Runs go next to the session's scratchpad (hook input since Claude Code 2.1.257).
dir=$(python3 -I -c '
import json, os, sys
d = json.load(sys.stdin).get("scratchpad_dir")
d and sys.stdout.write(os.path.dirname(d.rstrip("/")))' 2>/dev/null)
[ -n "$dir" ] && printf "%s\n" "BASHFUL_ROOT='$(q "$dir")/bashful'; export BASHFUL_ROOT" >> "$CLAUDE_ENV_FILE"
printf "%s\n" "__bashful_root='$root'; . \"\$__bashful_root/harnesses/claude/env-file.sh\"; unset __bashful_root" >> "$CLAUDE_ENV_FILE"
