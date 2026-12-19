# bash completion for prompts

_prompts()
{
	local cur prev words cword
	_init_completion || return

	case "$prev" in
		-d|--workspace)
			_filedir -d
			return
			;;
		-t|--tool)
			COMPREPLY=($(compgen -W 'cursor windsurf antigravity chatgpt codebuddy qoder trae kiro vscode claude' -- "$cur"))
			return
			;;
	esac

	if [[ $cur == -* ]]; then
		COMPREPLY=($(compgen -W '--all --workspace --tool --json --case-sensitive --verbose --quiet --help --version' -- "$cur"))
		return
	fi

	if [[ $cword -eq 1 ]]; then
		COMPREPLY=($(compgen -W 'list find import export' -- "$cur"))
		return
	fi

	_filedir
}

complete -F _prompts prompts
