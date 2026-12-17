# Shares the bash environment with fish: the variables ~/.exports and
# ~/.environment set or unset, PATH included, and the private functions
# ~/.environment defines, which run in bash.

status is-interactive; or status is-login; or return

set -g __bash_files 'shopt -s expand_aliases; for f in ~/.functions ~/.exports ~/.environment; do [ -f "$f" ] && source "$f" >/dev/null; done'

# Copy what sourcing the bash files sets or unsets in the environment.
function __bash_import_env
    set -l skip _ SHLVL PWD OLDPWD
    set -l seen

    for entry in (bash -c "$__bash_files; env -0" | string split0)
        set -l kv (string split -m1 = -- $entry)
        set -l name $kv[1]

        if contains -- $name $skip; or string match -q 'BASH_*' -- $name
            continue
        end

        set -a seen $name

        if test "$name" = PATH
            set -gx PATH (string split : -- $kv[2])
        else if test "$$name" != "$kv[2]"
            set -gx $name $kv[2]
        end
    end

    for name in (set --names --export)
        if not contains -- $name $seen $skip
            set -e $name
        end
    end
end

__bash_import_env

# Each function ~/.environment adds runs in bash with all three files sourced,
# so it can call the others; fish's own functions keep their meaning.
function __bash_wrap_private_functions
    set -l names (bash -c '
        for f in ~/.functions ~/.exports; do [ -f "$f" ] && source "$f"; done
        before=$(compgen -A function | sort)
        [ -f ~/.environment ] && source ~/.environment >/dev/null
        comm -13 <(echo "$before") <(compgen -A function | sort)
    ' 2>/dev/null)

    for fn in $names
        functions -q -- $fn; and continue
        function $fn --inherit-variable fn --description "bash function from ~/.environment"
            bash -c "$__bash_files; \"\$@\"" bash $fn $argv
        end
    end
end

__bash_wrap_private_functions
