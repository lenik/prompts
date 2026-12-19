# prompts

`prompts` 用于读取和写入本地 AI 编程工具的缓存，以列出、搜索、导出和导入历史用户提示词，并以适合版本控制（VCS）的 Markdown 会话文件形式保存在项目目录中。

支持的工具（按工作区自动检测）：

- **Cursor / Grok Build**（`cursor`）
- **Windsurf / Devin**（`windsurf`）
- **Antigravity**（`antigravity`）
- **ChatGPT / Codex**（`chatgpt`）
- **CodeBuddy**（`codebuddy`）
- **Qoder**（`qoder`）
- **Trae**（`trae`）
- **Kiro**（`kiro`）
- **VS Code / Copilot / VSCodium**（`vscode`）
- **Claude Code**（`claude`）
- **Cline**（`cline`）/ **Roo Code**（`roocode`）
- **Continue**（`continue`）/ **通义灵码**（`lingma`）
- **Aider**（`aider`）/ **Zed**（`zed`）/ **OpenCode**（`opencode`）/ **Gemini CLI**（`gemini`）

## 仓库结构

- `src/` - Python 源码（`prompts.py` 命令行入口与 `prompts_commons.py` 核心模块）
- `tests/` - Python 单元测试（`unittest`）
- `debian/` - Debian 打包元数据
- `po/` - gettext 翻译目录
- `man/` - AsciiDoc man 页源文件（`man/prompts.adoc`）
- `meson.build` - 安装、测试与辅助目标

## 用法

```bash
prompts [OPTION]... [COMMAND] [ARG]...
```

子命令：

- `list` — 列出检测到的工具缓存中的历史提示词
- `find PATTERN` — 在工具缓存中搜索匹配的提示词
- `import [PATH]` — 从 Markdown 文件或目录导入提示词到当前工作区缓存（默认：`.vibe`）
- `export [PATH]` — 导出提示词为 Markdown 会话文件（默认命令；默认目录：`.vibe`，已有文件仅追加新条目，不覆盖手动修改）
- `sync [PATH]` — 双向同步 `.vibe` 与当前工作区工具缓存
- `stats` — 统计提示词数量、时间范围及耗时（按工具与工作区汇总）
- `install [PATH]` — 配置 git `pre-commit` 钩子在提交前自动导出提示词（`--uninstall` 移除）
- `reformat [PATH]`（别名 `compact`）— 规范化手动编辑过的 Markdown 会话文件

选项：

- `-a`, `--all` — 扫描缓存中的所有工作区
- `-d`, `--workspace DIR` — 指定工作区目录（可重复指定；第一个为主目录，用于默认保存 `.vibe/`，其余为历史参考路径；若路径含 `/archive/` 或 `/archived/` 会自动加入去除后的路径）
- `-t`, `--tool TOOL` — 仅处理指定工具（默认自动检测）
- `--gap MIN` — 会话切分间隔（分钟，默认：`120`）
- `--archive-dir NAME` — 额外指定归档目录名以自动补全（可重复）
- `--yaml` — 在导出/格式化后的 Markdown 中使用 YAML frontmatter（`---`）
- `--with-responses` — 可用时从对话记录中附加助手回复块
- `--uninstall` — 移除 git `pre-commit` 钩子（配合 `install` 使用）
- `--json` — 以 JSON 格式输出结果（用于 `list`/`find`/`stats`）
- `-s`, `--case-sensitive` — `find` 使用区分大小写匹配
- `-v`, `--verbose` — 输出更详细的日志（可重复）
- `-q`, `--quiet` — 减少输出信息
- `-h`, `--help` — 显示帮助信息并退出
- `--version` — 显示版本信息并退出

## Markdown 存储格式（`.vibe/<session-timestamp>.md`）

```markdown
## 可选会话标题

tool: cursor
workspace: /path/to/project
session: 2026-12-19_19-02-50

- [x] prompt firstline [at:: 2026-12-19 19:02:50] [spent:: 3m4s] [type:: composer] [cmd:: 4] ^87a5d15f-6287-4cde-9e8a-fed5b37bb6f1
    other lines
    indented

    > response
    > (optional)
```

## 构建与测试

```bash
sudo apt install meson ninja-build python3 gettext asciidoctor
meson setup build
ninja -C build
meson test -C build
```

## 安装与 Debian 打包

```bash
meson install -C build
dpkg-buildpackage -us -uc
```

## 许可证

Copyright (C) 2026 Lenik <prompts@bodz.net>

采用 **AGPL-3.0-or-later** 许可。
本项目明确反对 AI 剥削与 AI 霸权，反对无脑 MIT 式许可证和政治愚蠢的 BSD 式许可证。
完整文本及项目补充条款见 `LICENSE`。
