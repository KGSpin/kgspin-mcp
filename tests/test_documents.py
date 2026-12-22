from __future__ import annotations

from pathlib import Path

import pytest

from kgspin_mcp.documents import DocumentsRefused, Limits, collect
from kgspin_mcp.paths import PathPolicy, PathRefused


@pytest.fixture
def pol(tmp_path: Path) -> PathPolicy:
    return PathPolicy([tmp_path], tmp_path / "out")


def test_folder_glob_and_file(tmp_path: Path, pol: PathPolicy) -> None:
    d = tmp_path / "docs"
    d.mkdir()
    for n in ("a.txt", "b.md", "c.txt"):
        (d / n).write_text(f"{n} text.")
    docs, notes = collect(["docs"], pol, Limits())
    assert [x.label for x in docs] == ["a", "b", "c"]
    docs, _ = collect(["docs/*.txt"], pol, Limits())
    assert [x.path.name for x in docs] == ["a.txt", "c.txt"]
    docs, _ = collect([str(d / "b.md")], pol, Limits())
    assert docs[0].sha256 and docs[0].size == len("b.md text.")


def test_other_formats_say_convert_first(tmp_path: Path, pol: PathPolicy) -> None:
    (tmp_path / "r.docx").write_bytes(b"PK\x03\x04")
    (tmp_path / "ok.txt").write_text("fine.")
    docs, notes = collect(["r.docx", "ok.txt"], pol, Limits())
    assert [x.label for x in docs] == ["ok"]
    assert any("Word" in n and "convert it to plain text" in n for n in notes)
    with pytest.raises(DocumentsRefused, match="convert it to plain text"):
        collect(["r.docx"], pol, Limits())


def test_binary_and_non_utf8_refused(tmp_path: Path, pol: PathPolicy) -> None:
    (tmp_path / "nul.txt").write_bytes(b"a\x00b")
    (tmp_path / "latin.txt").write_bytes("caf\xe9".encode("latin-1"))
    with pytest.raises(DocumentsRefused) as e:
        collect(["nul.txt", "latin.txt"], pol, Limits())
    assert "NUL" in str(e.value) and "UTF-8" in str(e.value)


def test_caps(tmp_path: Path, pol: PathPolicy) -> None:
    for i in range(4):
        (tmp_path / f"d{i}.txt").write_text("x" * 100)
    with pytest.raises(DocumentsRefused, match="--max-files"):
        collect(["*.txt"], pol, Limits(max_files=3))
    with pytest.raises(DocumentsRefused, match="per-file cap"):
        collect(["*.txt"], pol, Limits(max_file_bytes=50))
    with pytest.raises(DocumentsRefused, match="--max-total-bytes"):
        collect(["*.txt"], pol, Limits(max_total_bytes=250))


def test_duplicate_stems_get_unique_labels(tmp_path: Path, pol: PathPolicy) -> None:
    for sub in ("a", "b"):
        (tmp_path / sub).mkdir()
        (tmp_path / sub / "Report One.txt").write_text(sub)
    docs, _ = collect(["a/Report One.txt", "b/Report One.txt"], pol, Limits())
    assert [d.label for d in docs] == ["report-one", "report-one-2"]


def test_recursive_skips_sealed_and_hidden(tmp_path: Path, pol: PathPolicy) -> None:
    for sub in ("top/inner", "top/gold", "top/.hidden"):
        (tmp_path / sub).mkdir(parents=True)
        (tmp_path / sub / "x.txt").write_text("text")
    docs, _ = collect(["top"], pol, Limits(), recursive=True)
    assert [d.path.parent.name for d in docs] == ["inner"]
    with pytest.raises(DocumentsRefused, match="recursive=true"):
        collect(["top"], pol, Limits())


def test_outside_root_refused(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    (tmp_path / "x.txt").write_text("x")
    with pytest.raises(PathRefused):
        collect([str(tmp_path / "x.txt")], PathPolicy([root], root / "out"), Limits())
    with pytest.raises(DocumentsRefused, match="no file matches"):
        collect([str(root / "*.txt")], PathPolicy([root], root / "out"), Limits())


def test_no_paths() -> None:
    with pytest.raises(DocumentsRefused, match="no paths"):
        collect([], PathPolicy([Path.cwd()], Path.cwd() / "o"), Limits())
