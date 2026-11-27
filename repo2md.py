#!/usr/bin/env python3
"""Repo2MD: Pack a repository into a single Markdown file for LLMs.

License: MIT
"""

from __future__ import annotations

import argparse
import fnmatch
import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

__version__ = "0.2.0"

# Directories that are always skipped, even when they are not in .gitignore.
IGNORE_DIRS = {
    ".git",
    ".svn",
    ".hg",
    "node_modules",
    "target",
    "__pycache__",
    ".venv",
    "venv",
    "ENV",
    "dist",
    "build",
    ".idea",
    ".vscode",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
}

# Files that usually only add noise to the LLM context.
IGNORE_FILES = {
    "package-lock.json",
    "yarn.lock",
    "pnpm-lock.yaml",
    "Cargo.lock",
    "poetry.lock",
    "repo_content.md",
}

FILENAME_LANGUAGES = {
    ".env": "dotenv",
    ".gitignore": "gitignore",
    ".gitattributes": "gitignore",
    ".SRCINFO": "ini",
    "CMakeLists.txt": "cmake",
    "Dockerfile": "dockerfile",
    "Makefile": "makefile",
    "PKGBUILD": "bash",
    "Procfile": "text",
    "README": "markdown",
    "Rakefile": "ruby",
    "justfile": "makefile",
    "pyproject.toml": "toml",
}

EXTENSION_LANGUAGES = {
    ".bash": "bash",
    ".c": "c",
    ".cc": "cpp",
    ".cfg": "ini",
    ".clj": "clojure",
    ".cmake": "cmake",
    ".conf": "ini",
    ".cpp": "cpp",
    ".cs": "csharp",
    ".css": "css",
    ".dart": "dart",
    ".dockerfile": "dockerfile",
    ".el": "lisp",
    ".ex": "elixir",
    ".exs": "elixir",
    ".fish": "fish",
    ".go": "go",
    ".gradle": "groovy",
    ".graphql": "graphql",
    ".h": "c",
    ".hpp": "cpp",
    ".html": "html",
    ".ini": "ini",
    ".java": "java",
    ".jl": "julia",
    ".js": "javascript",
    ".json": "json",
    ".json5": "json5",
    ".jsx": "jsx",
    ".kt": "kotlin",
    ".kts": "kotlin",
    ".less": "less",
    ".lua": "lua",
    ".md": "markdown",
    ".mjs": "javascript",
    ".nix": "nix",
    ".php": "php",
    ".pl": "perl",
    ".proto": "protobuf",
    ".ps1": "powershell",
    ".py": "python",
    ".r": "r",
    ".rb": "ruby",
    ".rs": "rust",
    ".rst": "rst",
    ".sass": "sass",
    ".scala": "scala",
    ".scss": "scss",
    ".sh": "bash",
    ".sql": "sql",
    ".svelte": "svelte",
    ".swift": "swift",
    ".tf": "hcl",
    ".toml": "toml",
    ".ts": "typescript",
    ".tsx": "tsx",
    ".txt": "text",
    ".vue": "vue",
    ".xml": "xml",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".zig": "zig",
    ".zsh": "bash",
}

MODEL_ENCODINGS = {
    "gpt-4o": "o200k_base",
    "gpt-4.1": "o200k_base",
    "gpt-5": "o200k_base",
    "o1": "o200k_base",
    "o3": "o200k_base",
    "o4": "o200k_base",
    "gpt-4": "cl100k_base",
    "gpt-3.5": "cl100k_base",
    "text-embedding": "cl100k_base",
    "claude": "o200k_base",
    "gemini": "o200k_base",
}

MODEL_CONTEXT_WINDOWS = {
    "gpt-4o": 128_000,
    "gpt-4.1": 1_047_576,
    "gpt-5": 400_000,
    "o1": 200_000,
    "o3": 200_000,
    "o4": 200_000,
    "gpt-4-turbo": 128_000,
    "gpt-4": 8_192,
    "gpt-3.5": 16_385,
    "claude": 200_000,
    "gemini": 1_000_000,
}

DEFAULT_MODEL = "gpt-4o"
DEFAULT_CONTEXT_WINDOW = 128_000
DEFAULT_MAX_FILE_SIZE = 1_048_576


class TokenizerError(RuntimeError):
    """Raised when the tiktoken backend cannot be initialised."""


@dataclass
class FileStats:
    """Token statistics for a single file."""

    path: str
    tokens: int


def _lookup(mapping: Dict[str, int], model: str, default: int) -> int:
    """Return the value for the longest model prefix present in *mapping*."""
    matches = [key for key in mapping if model.startswith(key)]
    if matches:
        return mapping[max(matches, key=len)]
    return default


def encoding_for_model(model: str) -> str:
    """Return the tiktoken encoding name used by *model*."""
    matches = [key for key in MODEL_ENCODINGS if model.startswith(key)]
    if matches:
        return MODEL_ENCODINGS[max(matches, key=len)]
    return "o200k_base"


def context_window_for_model(model: str) -> int:
    """Return the context window size for *model* in tokens."""
    return _lookup(MODEL_CONTEXT_WINDOWS, model, DEFAULT_CONTEXT_WINDOW)


class TokenCounter:
    """Count tokens with tiktoken using the encoding of a given model."""

    def __init__(self, model: str = DEFAULT_MODEL, encoding_name: Optional[str] = None):
        self.model = model
        self.encoding_name = encoding_name or encoding_for_model(model)
        self.context_window = context_window_for_model(model)

        try:
            import tiktoken
        except ImportError as exc:  # pragma: no cover - depends on environment
            raise TokenizerError(
                "The 'tiktoken' package is required. Install it with: "
                "pip install tiktoken"
            ) from exc

        try:
            self._encoding = tiktoken.get_encoding(self.encoding_name)
        except Exception as exc:  # pragma: no cover - network/cache failures
            raise TokenizerError(
                f"Could not load tiktoken encoding '{self.encoding_name}'. "
                "The first run downloads the encoding files; make sure network "
                "access is available or set TIKTOKEN_CACHE_DIR to a pre-filled "
                f"cache. Original error: {exc}"
            ) from exc

    def count(self, text: str) -> int:
        """Return the number of tokens in *text*."""
        if not text:
            return 0
        return len(self._encoding.encode(text, disallowed_special=()))


def apply_token_budget(
    files: Sequence[str],
    contents: Dict[str, str],
    counter: TokenCounter,
    max_tokens: Optional[int],
) -> Tuple[List[str], List[str]]:
    """Keep files until the token budget is exhausted.

    Returns a tuple of (kept_files, skipped_files). Files are processed in the
    given order, so callers can prioritise important paths.
    """
    if max_tokens is None:
        return list(files), []

    kept: List[str] = []
    skipped: List[str] = []
    total = 0
    for rel_path in files:
        cost = counter.count(contents[rel_path])
        if total + cost <= max_tokens:
            kept.append(rel_path)
            total += cost
        else:
            skipped.append(rel_path)
    return kept, skipped


class Repo2MD:
    """Collect repository files and render them as a single Markdown document."""

    def __init__(
        self,
        source_path: str,
        output_file: str = "repo_content.md",
        *,
        include: Optional[Sequence[str]] = None,
        exclude: Optional[Sequence[str]] = None,
        max_file_size: int = DEFAULT_MAX_FILE_SIZE,
    ):
        self.source_path = Path(source_path).resolve()
        self.output_file = Path(output_file)
        self.output_resolved = self.output_file.resolve()
        self.include = list(include or [])
        self.exclude = list(exclude or [])
        self.max_file_size = max_file_size
        self.gitignore_spec = None
        self._load_gitignore()

    def _load_gitignore(self) -> None:
        """Load root .gitignore rules for the filesystem fallback."""
        gitignore_path = self.source_path / ".gitignore"
        if not gitignore_path.is_file():
            return
        try:
            import pathspec
        except ImportError as exc:  # pragma: no cover - depends on environment
            raise RuntimeError(
                "The 'pathspec' package is required. Install it with: "
                "pip install pathspec"
            ) from exc

        try:
            with open(gitignore_path, "r", encoding="utf-8") as handle:
                patterns = [
                    line.strip()
                    for line in handle.read().splitlines()
                    if line.strip() and not line.strip().startswith("#")
                ]
            if patterns:
                if hasattr(pathspec, "GitIgnoreSpec"):
                    self.gitignore_spec = pathspec.GitIgnoreSpec.from_lines(patterns)
                else:  # pathspec < 0.10.3
                    self.gitignore_spec = pathspec.PathSpec.from_lines(
                        "gitwildmatch", patterns
                    )
                print(f"Loaded {len(patterns)} pattern(s) from .gitignore")
        except Exception as exc:
            print(f"Warning: Could not parse .gitignore: {exc}")

    def _should_ignore(self, path: Path) -> bool:
        """Check a path against root .gitignore rules."""
        if self.gitignore_spec is None:
            return False
        try:
            rel_path = path.relative_to(self.source_path)
            path_str = str(rel_path) + ("/" if path.is_dir() else "")
            return self.gitignore_spec.match_file(path_str)
        except ValueError:
            return False

    @staticmethod
    def is_binary(file_path: Path) -> bool:
        """Return True when the first chunk of the file contains NUL bytes."""
        try:
            with open(file_path, "rb") as handle:
                chunk = handle.read(2048)
            return b"\0" in chunk
        except OSError:
            return True

    def _matches_any(self, rel_path: str, patterns: Sequence[str]) -> bool:
        """Return True when *rel_path* matches at least one glob."""
        for pattern in patterns:
            candidate = pattern.strip()
            if not candidate:
                continue
            if fnmatch.fnmatch(rel_path, candidate):
                return True
            if fnmatch.fnmatch(Path(rel_path).name, candidate):
                return True
            if not any(char in candidate for char in "*?["):
                normalized = candidate.rstrip("/")
                if rel_path == normalized or rel_path.startswith(normalized + "/"):
                    return True
        return False

    def _passes_patterns(self, rel_path: str) -> bool:
        if self.include and not self._matches_any(rel_path, self.include):
            return False
        if self.exclude and self._matches_any(rel_path, self.exclude):
            return False
        return True

    def _is_candidate(self, rel_path: str) -> bool:
        """Validate a path against hardcoded, pattern and binary filters."""
        rel = Path(rel_path)
        if any(part in IGNORE_DIRS for part in rel.parts[:-1]):
            return False
        if rel.name in IGNORE_FILES:
            return False
        if not self._passes_patterns(rel.as_posix()):
            return False

        full_path = self.source_path / rel
        try:
            if not full_path.is_file():
                return False
            if full_path.resolve() == self.output_resolved:
                return False
            if self.max_file_size and full_path.stat().st_size > self.max_file_size:
                return False
        except OSError:
            return False
        return not self.is_binary(full_path)

    def _git_files(self) -> Optional[List[str]]:
        """Return paths from git, or None when git filtering is unavailable."""
        if not (self.source_path / ".git").exists():
            return None
        try:
            result = subprocess.run(
                [
                    "git",
                    "-C",
                    str(self.source_path),
                    "ls-files",
                    "--cached",
                    "--others",
                    "--exclude-standard",
                    "-z",
                ],
                check=True,
                capture_output=True,
            )
        except (OSError, subprocess.CalledProcessError):
            return None
        return [
            item
            for item in result.stdout.decode("utf-8", "replace").split("\0")
            if item
        ]

    def _walk_files(self) -> List[str]:
        """Walk the filesystem, applying root .gitignore rules."""
        found: List[str] = []
        for root, dirs, files in os.walk(self.source_path):
            root_path = Path(root)
            dirs[:] = [
                name
                for name in dirs
                if name not in IGNORE_DIRS
                and not self._should_ignore(root_path / name)
            ]
            for name in files:
                full_path = root_path / name
                if name in IGNORE_FILES or self._should_ignore(full_path):
                    continue
                found.append(str(full_path.relative_to(self.source_path)))
        return found

    def get_all_files(self) -> List[str]:
        """Return all relevant files as sorted POSIX-style relative paths."""
        git_files = self._git_files()
        source = "git" if git_files is not None else "filesystem"
        candidates = git_files if git_files is not None else self._walk_files()
        files = sorted({path for path in candidates if self._is_candidate(path)})
        print(f"Discovered {len(files)} file(s) via {source}.")
        return files

    @staticmethod
    def generate_tree(selected_files: Sequence[str], root_name: str = "project") -> str:
        """Render a nested directory tree for the selected files."""
        tree: Dict[str, dict] = {}
        for rel_path in selected_files:
            node = tree
            for part in Path(rel_path).parts:
                node = node.setdefault(part, {})

        lines = [f"{root_name}/"]

        def render(node: Dict[str, dict], prefix: str = "") -> None:
            items = sorted(
                node.items(), key=lambda item: (not item[1], item[0].lower())
            )
            for index, (name, child) in enumerate(items):
                last = index == len(items) - 1
                connector = "└── " if last else "├── "
                suffix = "/" if child else ""
                lines.append(f"{prefix}{connector}{name}{suffix}")
                if child:
                    render(child, prefix + ("    " if last else "│   "))

        render(tree)
        return "\n".join(["```", *lines, "```"])

    @staticmethod
    def _get_markdown_fence(content: str) -> str:
        """Pick a backtick fence that cannot be closed by the file content."""
        max_backticks = current = 0
        for char in content:
            if char == "`":
                current += 1
                max_backticks = max(max_backticks, current)
            else:
                current = 0
        return "`" * max(3, max_backticks + 1)

    @staticmethod
    def detect_language(file_path: str) -> str:
        """Return a Markdown language tag for a file path."""
        path = Path(file_path)
        if path.name in FILENAME_LANGUAGES:
            return FILENAME_LANGUAGES[path.name]
        if path.name.startswith("Dockerfile"):
            return "dockerfile"
        return EXTENSION_LANGUAGES.get(path.suffix.lower(), "text")

    @staticmethod
    def render_stats(
        stats: Sequence[FileStats], counter: TokenCounter, total: int
    ) -> str:
        """Render an optional Markdown block with token statistics."""
        lines = [
            "## Token Statistics",
            "",
            f"- Model: `{counter.model}`",
            f"- Encoding: `{counter.encoding_name}`",
            f"- Files: {len(stats)}",
            f"- Total tokens: {total:,}",
            f"- Context window: {counter.context_window:,} tokens",
        ]
        if counter.context_window:
            lines.append(
                f"- Context usage: {total / counter.context_window * 100:.2f}%"
            )
        lines.extend(["", "| File | Tokens |", "| --- | ---: |"])
        for item in stats:
            safe_path = item.path.replace("|", "\\|")
            lines.append(f"| `{safe_path}` | {item.tokens:,} |")
        return "\n".join(lines)

    def write_markdown(
        self,
        selected_files: Sequence[str],
        contents: Dict[str, str],
        stats: Sequence[FileStats],
        counter: TokenCounter,
        total: int,
        include_stats: bool,
    ) -> Path:
        """Write the final Markdown document and return its path."""
        self.output_file.parent.mkdir(parents=True, exist_ok=True)
        with open(self.output_file, "w", encoding="utf-8") as out:
            out.write(f"# Repository Structure: {self.source_path.name}\n\n")
            out.write("## Directory Tree\n")
            out.write(self.generate_tree(selected_files, self.source_path.name))
            out.write("\n\n")
            if include_stats:
                out.write(self.render_stats(stats, counter, total))
                out.write("\n\n")
            out.write("---\n\n")

            for rel_path in selected_files:
                content = contents[rel_path]
                language = self.detect_language(rel_path)
                fence = self._get_markdown_fence(content)
                out.write(f"### File: {rel_path}\n")
                out.write(f"{fence}{language}\n")
                out.write(content)
                if not content.endswith("\n"):
                    out.write("\n")
                out.write(f"{fence}\n\n")
        return self.output_file.resolve()

    @staticmethod
    def select_files(files: Sequence[str]) -> List[str]:
        """Ask the user which files to include."""
        try:
            import questionary
        except ImportError as exc:  # pragma: no cover - depends on environment
            raise RuntimeError(
                "The 'questionary' package is required for interactive mode. "
                "Install it with: pip install questionary"
            ) from exc

        answer = questionary.checkbox(
            "Select files/directories to include in the final Markdown:",
            choices=[questionary.Choice(path, checked=True) for path in files],
        ).ask()
        return list(answer or [])

    def process(
        self,
        *,
        interactive: bool,
        max_tokens: Optional[int],
        stats_header: bool,
        counter: TokenCounter,
    ) -> int:
        """Run discovery, selection, token accounting and Markdown writing."""
        all_files = self.get_all_files()
        if not all_files:
            print("No matching files found.")
            print("Try checking your .gitignore or project path.")
            return 1

        selected = self.select_files(all_files) if interactive else list(all_files)
        if not selected:
            print("Nothing selected.")
            return 1

        contents: Dict[str, str] = {}
        for rel_path in selected:
            try:
                contents[rel_path] = (self.source_path / rel_path).read_text(
                    encoding="utf-8", errors="replace"
                )
            except OSError as exc:
                contents[rel_path] = f"Error reading file: {exc}"

        selected, skipped = apply_token_budget(
            selected, contents, counter, max_tokens
        )
        if skipped:
            print(
                f"Token budget of {max_tokens:,} exceeded; "
                f"skipped {len(skipped)} file(s):"
            )
            for rel_path in skipped:
                print(f"  - {rel_path}")
        if not selected:
            print("No files fit into the token budget.")
            return 1

        stats = [
            FileStats(rel_path, counter.count(contents[rel_path]))
            for rel_path in selected
        ]
        total = sum(item.tokens for item in stats)
        print_token_summary(stats, counter, total)

        output_path = self.write_markdown(
            selected, contents, stats, counter, total, stats_header
        )
        print(f" Done! File saved to: {output_path}")
        return 0


def print_token_summary(
    stats: Sequence[FileStats], counter: TokenCounter, total: int
) -> None:
    """Print the token summary to the terminal."""
    print(
        f"\nToken summary (model={counter.model}, "
        f"encoding={counter.encoding_name}):"
    )
    for item in sorted(stats, key=lambda entry: entry.tokens, reverse=True)[:10]:
        print(f"  {item.tokens:>10,}  {item.path}")
    if len(stats) > 10:
        print(f"  ... and {len(stats) - 10} more file(s)")
    percent = total / counter.context_window * 100 if counter.context_window else 0.0
    print(
        f"  {total:>10,}  TOTAL "
        f"({percent:.1f}% of {counter.context_window:,} tokens)"
    )


def clone_git_repo(repo_url: str) -> Optional[str]:
    """Clone a remote repository into a temporary directory."""
    temp_dir = tempfile.mkdtemp(prefix="repo2md-")
    print(f"Cloning repository {repo_url} into a temporary folder...")
    try:
        subprocess.run(
            ["git", "clone", "--depth", "1", repo_url, temp_dir],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        return temp_dir
    except subprocess.CalledProcessError as exc:
        shutil.rmtree(temp_dir, ignore_errors=True)
        print(f"Git Error: {exc.stderr.decode(errors='replace')}")
        return None


def _ask_text(message: str, default: str) -> str:
    """Prompt for a text value with questionary."""
    import questionary

    return questionary.text(message, default=default).ask() or default


def build_parser() -> argparse.ArgumentParser:
    """Build the command line argument parser."""
    parser = argparse.ArgumentParser(
        prog="repo2md",
        description="Compile a repository into a single Markdown file for LLMs.",
    )
    parser.add_argument(
        "target",
        nargs="?",
        help="Local directory or Git URL. Omit to use the interactive prompt.",
    )
    parser.add_argument(
        "-o",
        "--output",
        default=None,
        help="Output Markdown file (default: repo_content.md).",
    )
    parser.add_argument(
        "--all",
        action="store_true",
        help="Include every discovered file without an interactive prompt.",
    )
    parser.add_argument(
        "--include",
        action="append",
        default=[],
        metavar="GLOB",
        help="Only include paths matching this glob (can be repeated).",
    )
    parser.add_argument(
        "--exclude",
        action="append",
        default=[],
        metavar="GLOB",
        help="Exclude paths matching this glob (can be repeated).",
    )
    parser.add_argument(
        "--model",
        default=DEFAULT_MODEL,
        help=f"Model used for the tokenizer context window (default: {DEFAULT_MODEL}).",
    )
    parser.add_argument(
        "--encoding",
        default=None,
        help="Explicit tiktoken encoding name (overrides --model detection).",
    )
    parser.add_argument(
        "--max-tokens",
        type=int,
        default=None,
        metavar="N",
        help="Stop adding files after N content tokens.",
    )
    parser.add_argument(
        "--max-file-size",
        type=int,
        default=DEFAULT_MAX_FILE_SIZE,
        metavar="BYTES",
        help=(
            "Skip files larger than this size; 0 disables the limit "
            f"(default: {DEFAULT_MAX_FILE_SIZE})."
        ),
    )
    parser.add_argument(
        "--stats",
        action="store_true",
        help="Add a token statistics table to the Markdown document.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    return parser


def _main(argv: Optional[Sequence[str]] = None) -> int:
    """Run the CLI and return a process exit code."""
    parser = build_parser()
    args = parser.parse_args(argv)
    interactive = not args.all and sys.stdin.isatty()

    target = args.target
    if not target:
        if args.all or not sys.stdin.isatty():
            parser.error("TARGET is required in non-interactive mode")
        print("--- Repo2MD: Repository to LLM-ready Markdown ---")
        target = _ask_text("Enter path to a local folder or a GitHub/GitLab URL:", "")
        if not target:
            return 1

    is_remote = target.startswith(("http://", "https://", "git@"))
    temp_path: Optional[str] = None

    try:
        if is_remote:
            temp_path = clone_git_repo(target)
            if not temp_path:
                return 1
            work_path = temp_path
        else:
            work_path = target
            if not Path(work_path).is_dir():
                print(f"Path '{work_path}' does not exist or is not a directory.")
                return 1

        output = args.output
        if output is None:
            output = (
                _ask_text("Enter output filename:", "repo_content.md")
                if interactive
                else "repo_content.md"
            )

        try:
            counter = TokenCounter(model=args.model, encoding_name=args.encoding)
        except TokenizerError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1

        processor = Repo2MD(
            work_path,
            output,
            include=args.include,
            exclude=args.exclude,
            max_file_size=args.max_file_size,
        )
        return processor.process(
            interactive=interactive,
            max_tokens=args.max_tokens,
            stats_header=args.stats,
            counter=counter,
        )
    finally:
        if temp_path and os.path.exists(temp_path):
            print("Cleaning up temporary files...")
            shutil.rmtree(temp_path, ignore_errors=True)


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Run the CLI, converting Ctrl+C into an exit code."""
    try:
        return _main(argv)
    except KeyboardInterrupt:
        print("\nExiting program.")
        return 130


if __name__ == "__main__":
    sys.exit(main())
