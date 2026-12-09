# Sourced inside the zsh or bash running a Bash tool command, after Claude's
# shell snapshot. Re-runs the whole script with plain -c: login startup already
# ran here and the environment is inherited.
if [ -n "${BASHFUL_ACTIVE-}" ]; then
  # Re-run: the snapshot just reset PATH, dropping the shims.
  if [ -n "${BASHFUL_SHIM_DIR-}" ]; then
    PATH=$BASHFUL_SHIM_DIR:$PATH
    # No shim sees a function that runs a program by path, as Claude's grep does.
    # Save its output like shim-wrapper does.
    __bashful_wrap() {
      [ -d "${BASHFUL_SHIM_FIFOS-}" ] || { "__bashful_orig_$@"; return; }
      # Parts are listed by pid. A pipeline stage's own pid keeps its place; the
      # subshell below is forked after the later stages.
      __bashful_at=$(exec /bin/sh -c 'echo $PPID')   # macOS bash 3.2 has no BASHPID
      [ "$__bashful_at" = "$$" ] && __bashful_at= || __bashful_at=$__bashful_at.
      (
        # zsh's MULTIOS would send the program's stdout down both the pipe and >&9.
        [ -n "${ZSH_VERSION-}" ] && setopt no_multios
        id=$__bashful_at$(exec /bin/sh -c 'echo $PPID')
        fifo=$BASHFUL_SHIM_FIFOS/$id run=$BASHFUL_SHIM_RUN/$id save=$run
        if [ -n "${BASHFUL_SHIM_BELL-}" ]; then   # as in shim-wrapper
          save=$fifo
          "$BASHFUL_SHIM_MKFIFO" "$fifo.out" "$fifo.err" 2>/dev/null || { "__bashful_orig_$@"; exit; }
        fi
        { printf '%s\n' "$1"; for a in "${@:2}"; do printf '%s\0' "$a"; done; } 2>/dev/null > "$run.meta"
        [ -n "${BASHFUL_SHIM_BELL-}" ] && { printf '%s\n' "$id"; } 2>/dev/null > "$BASHFUL_SHIM_BELL"
        # Their fallback, e.g. `command grep`, would otherwise be saved a second time.
        export BASHFUL_SHIM_FIFOS=
        { { { "__bashful_orig_$@" 9>&-; printf '%s\n' "$?" 2>/dev/null > "$run.exit"; } |
            { trap '' INT; exec "$BASHFUL_SHIM_TEE" -a "$save.out" 2>/dev/null 9>&-; }; } 2>&1 >&9 9>&- |
          ( trap '' INT; exec "$BASHFUL_SHIM_TEE" -a "$save.err" >&2 2>/dev/null 9>&- ); } 9>&1   # (): zsh runs a last stage in this shell
        rc=
        { read -r rc < "$run.exit"; } 2>/dev/null
        "$BASHFUL_SHIM_RM" -f "$fifo.out" "$fifo.err"
        exit "${rc:-1}"
      )
    }
    # Claude's run it with ARGV0= (zsh) or exec -a.
    if [ -n "${ZSH_VERSION-}" ]; then   # $functions: no fork; scanning typeset -f takes 150ms+
      eval 'for __bashful_n in ${(k)functions}; do
        case $functions[$__bashful_n] in *ARGV0=*|*"exec -a "*)
          functions[__bashful_orig_$__bashful_n]=$functions[$__bashful_n]
          functions[$__bashful_n]="__bashful_wrap $__bashful_n \"\$@\"" ;;
        esac
      done'
    else
      __bashful_n=
      while IFS= read -r __bashful_l; do
        case $__bashful_l in
          [!\ \	]*' () '|[!\ \	]*' () {') __bashful_n=${__bashful_l%% *} ;;
          *ARGV0=*|*'exec -a '*) if [ -n "$__bashful_n" ]; then
            __bashful_f=$(declare -f "$__bashful_n")
            eval "__bashful_orig_$__bashful_n${__bashful_f#"$__bashful_n"}"
            eval "$__bashful_n() { __bashful_wrap $__bashful_n \"\$@\"; }"
            __bashful_n=
          fi ;;
        esac
      done <<__bashful_EOF
$(declare -f)
__bashful_EOF
    fi
    unset __bashful_n __bashful_l __bashful_f
  fi
else
  if [ -n "${ZSH_VERSION-}" ]; then
    __bashful_script=${ZSH_EXECUTION_STRING-}
    __bashful_shell=$ZSH_ARGZERO
    case $__bashful_shell in /*) ;; *) __bashful_shell=${commands[${ZSH_ARGZERO:t}]:-$__bashful_shell} ;; esac
  else
    __bashful_script=${BASH_EXECUTION_STRING-}
    __bashful_shell=$BASH
  fi
  # Only Claude's own script, which holds the line that sourced this: some other
  # script around it (as in a shell started ahead) can't run a second time.
  case $__bashful_script in *__bashful_root=*)
    # Windows: exec leaves this bash as a stub that Claude kills; the run must notice.
    { read -r BASHFUL_OWNER < /proc/$$/winpid; } 2>/dev/null && export BASHFUL_OWNER
    exec "$__bashful_root/harnesses/claude/run-claude" "$__bashful_shell" -c "$__bashful_script" ;;
  esac
  unset __bashful_script __bashful_shell
fi
