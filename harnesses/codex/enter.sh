# Codex's snapshot wrapper sources $CODEX_HOME/shell_snapshots/... and then
# starts the shell again on the real command, re-exporting ZDOTDIR/BASH_ENV:
# keep them for that shell. Tool commands carry CODEX_TOOL_CALL_ID.
case $__bashful_cmd in
  *"/shell_snapshots/"*) __bashful_keep=1 ;;
  *) if [ -n "${CODEX_TOOL_CALL_ID-}" ]; then
       exec "$__bashful_core/run" "${TMPDIR:-/tmp}/bashful/codex" "$__bashful_shell" "$__bashful_flag" "$__bashful_cmd"
     fi ;;
esac
