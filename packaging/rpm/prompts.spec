# Version is injected by packaging/rpm/Makefile via `zfr version`.
# RPM Version cannot contain '-'; use `zfr version -r` (hyphens → '_').
# srcversion is the unsanitized Meson/git version and names the tarball.
%{!?version:%global version 0.0.0}
%{!?srcversion:%global srcversion %{version}}
%global debug_package %{nil}

Name:           prompts
Version:        %{version}
Release:        1%{?dist}
BuildArch:      noarch
Summary:        Read and write AI tool caches for user prompts

License:        AGPL-3.0-or-later
URL:            https://github.com/lenik/prompts
Packager:       Lenik <prompts@bodz.net>
Source0:        %{name}-%{srcversion}.tar.xz

BuildRequires:  meson
BuildRequires:  ninja-build
BuildRequires:  python3
BuildRequires:  gettext
BuildRequires:  asciidoctor

Requires:       python3

%description
prompts auto-detects and reads/writes local workspace caches for AI coding
tools (Cursor/Grok Build, Windsurf/Devin, Antigravity, ChatGPT/Codex) to
list, search, export, and import user prompt history as VCS-friendly Markdown
session files.

%prep
%setup -q -n %{name}-%{srcversion}

%build
meson setup build \
    --prefix=%{_prefix} \
    --bindir=%{_bindir} \
    --datadir=%{_datadir} \
    --mandir=%{_mandir} \
    --sysconfdir=%{_sysconfdir} \
    --localstatedir=%{_localstatedir} \
    --buildtype=plain
meson compile -C build

%install
meson install -C build --destdir=%{buildroot}

%files
%{_bindir}/prompts
%{_datadir}/prompts/
%{_datadir}/bash-completion/completions/prompts
%{_mandir}/man1/prompts.1*
%{_mandir}/*/man1/prompts.1*
%{_datadir}/doc/%{name}/
%{_datadir}/locale/*/LC_MESSAGES/prompts.mo

%changelog
* Thu Aug 20 2026 Lenik <prompts@bodz.net>
- Align spec with debian/control (Meson, AGPL-3.0-or-later).
- Version comes from `zfr version`, the same method meson.build uses.
