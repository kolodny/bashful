#!/bin/sh
# Claude pastes CLAUDE_ENV_FILE into each Bash tool command's script, after
# sourcing its shell snapshot and before the command. The line added here
# re-runs that script under bashful. Must print nothing: hook output goes to Claude.
root=$(printf '%s' "$CLAUDE_PLUGIN_ROOT" | sed "s/'/'\\\\''/g")
printf "%s\n" "__bashful_root='$root'; . \"\$__bashful_root/harnesses/claude/env-file.sh\"; unset __bashful_root" >> "$CLAUDE_ENV_FILE"
