custom_target(
    'prompts-man-' + man_lang,
    input: 'prompts.adoc',
    output: 'prompts.1',
    command: man_cmd,
    build_by_default: true,
    install: true,
    install_dir: mandir / man_lang / 'man1',
)
