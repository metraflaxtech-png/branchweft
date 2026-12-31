# Optional Bash completion for branchweft. Source this file from a checkout.
_branchweft() {
    local cur prev word
    cur=${COMP_WORDS[COMP_CWORD]}
    prev=${COMP_WORDS[COMP_CWORD-1]}
    COMPREPLY=()

    local options="--help --version --preflight --reviewed --since-mark --key --with-patch --word-diff --repo --base --head --max-commits --timeout --top --html --no-html --json --open --force --color"
    local mark_options="--help --repo --key --timeout --list --json"
    local mr_options="--help --repo --project --reviewed --timeout --top --with-patch --word-diff --html --no-html --json --open --force --color"
    local pr_options="--help --repo --timeout --top --with-patch --word-diff --html --no-html --json --open --force --color"

    if [[ ( ${COMP_WORDS[1]} == pr || ${COMP_WORDS[1]} == mr ) && $COMP_CWORD -gt 1 ]]; then
        case $prev in
            --project|--reviewed|--timeout|--top) return ;;
            --repo)
                if [[ ${COMP_WORDS[1]} == mr ]]; then
                    while IFS= read -r word; do COMPREPLY+=("$word"); done < <(compgen -d -- "$cur")
                fi
                return ;;
            --html)
                while IFS= read -r word; do COMPREPLY+=("$word"); done < <(compgen -f -- "$cur")
                return ;;
            --color)
                while IFS= read -r word; do COMPREPLY+=("$word"); done < <(compgen -W "auto always never" -- "$cur")
                return ;;
        esac
        if [[ $cur == -* ]]; then
            [[ ${COMP_WORDS[1]} == mr ]] && pr_options=$mr_options
            while IFS= read -r word; do COMPREPLY+=("$word"); done < <(compgen -W "$pr_options" -- "$cur")
        fi
        return
    fi

    if [[ ${COMP_WORDS[1]} == mark && $COMP_CWORD -gt 1 ]]; then
        case $prev in
            --repo)
                while IFS= read -r word; do COMPREPLY+=("$word"); done < <(compgen -d -- "$cur")
                return ;;
            --key|--timeout) return ;;
        esac
        if [[ $cur == -* ]]; then
            while IFS= read -r word; do COMPREPLY+=("$word"); done < <(compgen -W "$mark_options" -- "$cur")
        fi
        return
    fi

    case $prev in
        --reviewed|--key|--base|--head|--max-commits|--timeout|--top) return ;;
        --repo)
            while IFS= read -r word; do COMPREPLY+=("$word"); done < <(compgen -d -- "$cur")
            return ;;
        --html)
            while IFS= read -r word; do COMPREPLY+=("$word"); done < <(compgen -f -- "$cur")
            return ;;
        --color)
            while IFS= read -r word; do COMPREPLY+=("$word"); done < <(compgen -W "auto always never" -- "$cur")
            return ;;
    esac

    if [[ $cur == -* ]]; then
        while IFS= read -r word; do COMPREPLY+=("$word"); done < <(compgen -W "$options" -- "$cur")
    else
        if [[ $COMP_CWORD -eq 1 ]]; then
            while IFS= read -r word; do COMPREPLY+=("$word"); done < <(compgen -W "mark pr mr" -- "$cur")
        fi
        while IFS= read -r word; do COMPREPLY+=("$word"); done < <(compgen -d -- "$cur")
    fi
}

complete -F _branchweft branchweft
