![AI-Friendly](https://img.shields.io/badge/AI--Friendly-Zone-green?style=flat-square)

# Repo2MD

**Repo2MD** is a CLI tool for developers that compiles the entire source code of a repository (either local or from GitHub) into a single, structured Markdown file.

The tool is specifically designed to prepare context for working with **LLMs** (ChatGPT, Claude, Gemini), allowing models to "see" your entire project as a whole. It also counts the resulting tokens with `tiktoken`, so you know whether the document fits into your model's context window.

## Features

* **Interactive or scriptable**: select files via an interactive checkbox prompt, or pass `--all` and flags for automation.
* **Token accounting**: exact `tiktoken` counts per file and in total, context-window usage, and a `--max-tokens` budget.
* **Smart filtering**: respects `.gitignore` (including nested files when run inside a Git repository) and automatically ignores binaries, locks, and system directories (`.git`, `node_modules`, `target`, `.venv`, etc.).
* **Safe code fences**: accurately embeds Markdown and nested backticks (`` ``` ``) without breaking the resulting formatting.
* **Git integration**: clone, extract, and clean up temporary repositories automatically by URL.

## Installation

> **Note:** the name `repo2md` on PyPI belongs to an unrelated project.
> This tool is published as **`repo2md-llm`**; the command is still `repo2md`.

### pip / pipx

```bash
pipx install repo2md-llm
# or
pip install repo2md-llm
```

From a checkout:

```bash
pip install .
```

### Arch Linux

```bash
git clone https://github.com/Sapo534/Repo2MD.git
cd Repo2MD
updpkgsums   # after the release tag is published
makepkg -si
```

### Dependencies

Runtime dependencies are `questionary`, `pathspec` and `tiktoken`. On Arch they
are packaged as `python-questionary`, `python-pathspec` and `python-tiktoken`.

The first token count downloads the tiktoken encoding files into the tiktoken
cache. For offline use, pre-fill the cache and point `TIKTOKEN_CACHE_DIR` at it.

## Usage

Interactive mode:

```bash
repo2md
```

Non-interactive mode:

```bash
# Local repository, all files, custom output
repo2md ./my-project --all -o context.md

# Only Python sources, report tokens inside the document
repo2md ./my-project --all --include '*.py' --stats

# Clone a remote repository and limit the context to 100k tokens
repo2md https://github.com/user/repo --all --model gpt-4o --max-tokens 100000
```

Useful flags:

| Flag | Description |
| --- | --- |
| `-o, --output` | Output Markdown file (default `repo_content.md`) |
| `--all` | Include every discovered file without prompting |
| `--include GLOB` | Only include matching paths (repeatable) |
| `--exclude GLOB` | Exclude matching paths (repeatable) |
| `--model` | Model used for the context window (default `gpt-4o`) |
| `--encoding` | Explicit tiktoken encoding name |
| `--max-tokens N` | Stop adding files after N content tokens |
| `--max-file-size BYTES` | Skip larger files; `0` disables the limit |
| `--stats` | Add a token statistics table to the Markdown |
| `--version` | Print the version |

## Development

```bash
python -m pip install -e ".[dev]"
ruff check repo2md.py tests
pytest -q
python -m build
```

## Release

`python -m build` produces the sdist and wheel for the `repo2md-llm` project.
Pushing a `v*` tag runs the GitHub Actions release workflow: it publishes to
PyPI via Trusted Publishing, builds the Arch package, and attaches the
distributions to the GitHub release. After the tag is pushed, refresh the Arch
checksum with `updpkgsums` (the PKGBUILD ships with `SKIP` until then).

## License

Distributed under the MIT License.
