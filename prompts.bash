# bash completion for prompts

_prompts()
{
	local cur prev words cword
	_init_completion || return

	case "$prev" in
		-w|--workspace|-c|--cache-dir)
			_filedir -d
			return
			;;
	esac

	if [[ $cur == -* ]]; then
		COMPREPLY=($(compgen -W '--all --workspace --cache-dir --json --case-sensitive --verbose --quiet --help --version' -- "$cur"))
		return
	fi

	if [[ $cword -eq 1 ]]; then
		COMPREPLY=($(compgen -W 'list find import export' -- "$cur"))
		return
	fi

	_filedir
}

complete -F _prompts prompts
