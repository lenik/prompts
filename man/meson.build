man_cmd = [
    asciidoctor,
    '-b', 'manpage',
    '-a', 'project-version=' + meson.project_version(),
    '-a', 'project-year=@0@'.format(project_year),
    '-a', 'project-author=' + project_author,
    '-a', 'project-email=' + project_email,
    '-o', '@OUTPUT@',
    '@INPUT@',
]

foreach man_lang : ['ar', 'de', 'es', 'fr', 'it', 'ja', 'ko', 'zh_CN']
    subdir(man_lang)
endforeach
