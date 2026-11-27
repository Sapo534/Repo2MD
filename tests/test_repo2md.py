import subprocess
import sys
import types

import pytest

import repo2md


class FakeEncoding:
    def encode(self, text, disallowed_special=()):
        return list(text)


class FakeCounter:
    model = "fake-model"
    encoding_name = "fake-encoding"
    context_window = 100

    def count(self, text):
        return len(text)


def test_markdown_fence_extends_backticks():
    assert repo2md.Repo2MD._get_markdown_fence("plain") == "```"
    assert repo2md.Repo2MD._get_markdown_fence("```") == "````"
    assert repo2md.Repo2MD._get_markdown_fence("````") == "`````"


def test_generate_tree():
    tree = repo2md.Repo2MD.generate_tree(
        ["README.md", "src/a.py", "src/lib/b.py"], "proj"
    )
    assert tree.startswith("```\nproj/")
    assert "├── src/" in tree
    assert "└── README.md" in tree
    assert "│   ├── lib/" in tree
    assert "│   │   └── b.py" in tree


@pytest.mark.parametrize(
    ("path", "language"),
    [
        ("app.py", "python"),
        ("Dockerfile", "dockerfile"),
        ("Dockerfile.dev", "dockerfile"),
        ("Makefile", "makefile"),
        ("pyproject.toml", "toml"),
        (".gitignore", "gitignore"),
        ("README.md", "markdown"),
        ("unknown.xyz", "text"),
    ],
)
def test_detect_language(path, language):
    assert repo2md.Repo2MD.detect_language(path) == language


def test_filesystem_discovery_respects_gitignore(tmp_path):
    (tmp_path / ".gitignore").write_text("secret.txt\nignored/\n", encoding="utf-8")
    (tmp_path / "keep.py").write_text("print('ok')\n", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("nope\n", encoding="utf-8")
    (tmp_path / "ignored").mkdir()
    (tmp_path / "ignored" / "nested.py").write_text("nope\n", encoding="utf-8")

    files = repo2md.Repo2MD(tmp_path).get_all_files()

    assert "keep.py" in files
    assert "secret.txt" not in files
    assert "ignored/nested.py" not in files


def test_binary_and_large_files_are_skipped(tmp_path):
    (tmp_path / "binary.bin").write_bytes(b"\0\1\2")
    (tmp_path / "large.txt").write_text("x" * 20, encoding="utf-8")
    (tmp_path / "small.txt").write_text("ok", encoding="utf-8")

    processor = repo2md.Repo2MD(tmp_path, max_file_size=10)
    files = processor.get_all_files()

    assert "small.txt" in files
    assert "binary.bin" not in files
    assert "large.txt" not in files


def test_include_and_exclude_patterns(tmp_path):
    (tmp_path / "a.py").write_text("a = 1\n", encoding="utf-8")
    (tmp_path / "b.txt").write_text("b\n", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "c.py").write_text("c = 1\n", encoding="utf-8")

    processor = repo2md.Repo2MD(
        tmp_path, include=["*.py"], exclude=["tests/*"]
    )
    files = processor.get_all_files()

    assert files == ["a.py"]


def test_git_discovery_uses_git_ls_files(tmp_path):
    try:
        subprocess.run(
            ["git", "init", "-q", str(tmp_path)], check=True, capture_output=True
        )
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("git is not available")

    (tmp_path / ".gitignore").write_text("ignored.txt\n", encoding="utf-8")
    (tmp_path / "tracked.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "untracked.py").write_text("y = 2\n", encoding="utf-8")
    (tmp_path / "ignored.txt").write_text("no\n", encoding="utf-8")
    subprocess.run(
        ["git", "-C", str(tmp_path), "add", "tracked.py"],
        check=True,
        capture_output=True,
    )

    files = repo2md.Repo2MD(tmp_path).get_all_files()

    assert "tracked.py" in files
    assert "untracked.py" in files
    assert "ignored.txt" not in files


def test_token_counter_uses_model_encoding(monkeypatch):
    fake_tiktoken = types.SimpleNamespace(
        get_encoding=lambda name: FakeEncoding()
    )
    monkeypatch.setitem(sys.modules, "tiktoken", fake_tiktoken)

    counter = repo2md.TokenCounter(model="gpt-4o")

    assert counter.encoding_name == "o200k_base"
    assert counter.context_window == 128_000
    assert counter.count("abcd") == 4
    assert counter.count("") == 0


def test_apply_token_budget():
    files = ["a.py", "b.py", "c.py"]
    contents = {"a.py": "1234", "b.py": "5678", "c.py": "9"}

    kept, skipped = repo2md.apply_token_budget(files, contents, FakeCounter(), 5)

    assert kept == ["a.py", "c.py"]
    assert skipped == ["b.py"]


def test_process_writes_markdown(tmp_path):
    source = tmp_path / "repo"
    source.mkdir()
    (source / "app.py").write_text("print('hi')\n", encoding="utf-8")
    (source / "notes.md").write_text("# Notes\n", encoding="utf-8")
    output = tmp_path / "context.md"

    processor = repo2md.Repo2MD(source, str(output))
    code = processor.process(
        interactive=False,
        max_tokens=None,
        stats_header=True,
        counter=FakeCounter(),
    )

    assert code == 0
    text = output.read_text(encoding="utf-8")
    assert "# Repository Structure: repo" in text
    assert "### File: app.py" in text
    assert "```python" in text
    assert "## Token Statistics" in text
    assert "Context usage:" in text


def test_max_tokens_skips_files(tmp_path, capsys):
    source = tmp_path / "repo"
    source.mkdir()
    (source / "a.txt").write_text("1234", encoding="utf-8")
    (source / "b.txt").write_text("5678", encoding="utf-8")
    output = tmp_path / "context.md"

    processor = repo2md.Repo2MD(source, str(output))
    code = processor.process(
        interactive=False,
        max_tokens=4,
        stats_header=False,
        counter=FakeCounter(),
    )

    assert code == 0
    text = output.read_text(encoding="utf-8")
    assert "### File: a.txt" in text
    assert "### File: b.txt" not in text
    assert "skipped 1 file(s)" in capsys.readouterr().out


def test_cli_version(capsys):
    with pytest.raises(SystemExit) as exc_info:
        repo2md.main(["--version"])

    assert exc_info.value.code == 0
    assert repo2md.__version__ in capsys.readouterr().out


def test_output_file_is_not_included(tmp_path):
    source = tmp_path / "repo"
    source.mkdir()
    (source / "a.py").write_text("x = 1\n", encoding="utf-8")
    output = source / "context.md"

    processor = repo2md.Repo2MD(source, str(output))
    files = processor.get_all_files()

    assert files == ["a.py"]
