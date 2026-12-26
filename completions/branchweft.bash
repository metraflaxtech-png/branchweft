# Bash completion for branchweft.
# Source this file, or copy it into your bash-completion completions directory:
#   source completions/branchweft.bash

_branchweft() {
    local cur prev words cword
    _init_completion || return

    local options="--help --version --preflight --reviewed --since-mark --key --with-patch --base --head --max-commits --timeout --top --html --no-html --json --open --force --color"
    local mark_options="--help --repo --key --timeout"

    if [[ ${words[1]} == mark ]]; then
        case $prev in
            --repo)
                _filedir -d
                return
                ;;
            --key|--timeout)
                return
                ;;
        esac
        COMPREPLY=( $(compgen -W "$mark_options" -- "$cur") )
        return
    fi

    case $prev in
        --reviewed|--since-mark|--key|--base|--head|--max-commits|--timeout|--top)
            return
            ;;
        --color)
            COMPREPLY=( $(compgen -W "auto always never" -- "$cur") )
            return
            ;;
    esac

    if [[ $cur == -* ]]; then
        COMPREPLY=( $(compgen -W "$options" -- "$cur") )
        return
    fi

    if [[ $cword -eq 1 ]]; then
        COMPREPLY=( $(compgen -W "mark" -- "$cur") )
        _filedir -d
        return
    fi

    _filedir -d
}

complete -F _branchweft branchweft
