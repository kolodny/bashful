# Codex sets ZDOTDIR to this folder, so zsh reads this first. ../enter.sh
# decides whether to re-run the command under bashful; otherwise ZDOTDIR and
# BASH_ENV are cleared and your own ~/.zshenv loads as usual.
__bashful_dest=${${(%):-%x}:h:h}
__bashful_core=$__bashful_dest/../../core
__bashful_cmd=${ZSH_EXECUTION_STRING-}
__bashful_shell=$ZSH_ARGZERO
[[ $__bashful_shell == /* ]] || __bashful_shell=${commands[${ZSH_ARGZERO:t}]:-$__bashful_shell}
if [[ -o login ]]; then __bashful_flag=-lc; else __bashful_flag=-c; fi
__bashful_keep=
[[ -n $__bashful_cmd && -z ${BASHFUL_ACTIVE-} ]] && . "$__bashful_dest/enter.sh"
[[ -n $__bashful_keep ]] || unset ZDOTDIR BASH_ENV
unset __bashful_dest __bashful_core __bashful_cmd __bashful_shell __bashful_flag __bashful_keep
[[ -f $HOME/.zshenv ]] && . "$HOME/.zshenv"
