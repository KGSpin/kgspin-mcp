from __future__ import annotations

import os
from pathlib import Path

import pytest

from kgspin_mcp.paths import PathPolicy, PathRefused, is_skipped_dir


def test_inside_allowed_root_is_read(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("x")
    pol = PathPolicy([tmp_path], tmp_path / "out")
    assert pol.source("a.txt") == (tmp_path / "a.txt").resolve()
    assert pol.source(tmp_path / "a.txt") == (tmp_path / "a.txt").resolve()


def test_outside_root_is_refused(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    pol = PathPolicy([root], root / "out")
    with pytest.raises(PathRefused, match="outside the folders"):
        pol.source(tmp_path / "elsewhere.txt")
    with pytest.raises(PathRefused):
        pol.source("../elsewhere.txt")


def test_symlink_out_of_root_is_refused(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    secret = tmp_path / "secret.txt"
    secret.write_text("s")
    os.symlink(secret, root / "link.txt")
    pol = PathPolicy([root], root / "out")
    with pytest.raises(PathRefused):
        pol.source(root / "link.txt")


def test_readonly_roots_are_readable_not_writable(tmp_path: Path) -> None:
    from kgspin_mcp.fsio import FileRefused
    root, shipped = tmp_path / "root", tmp_path / "shipped"
    root.mkdir()
    shipped.mkdir()
    pol = PathPolicy([root], root / "out", readonly_roots=[shipped])
    (root / "out").mkdir(mode=0o700)
    with pytest.raises(PathRefused, match="never as documents"):          # a data folder holds no documents
        pol.source(shipped / "b.json")
    assert pol.source(shipped / "b.json", data=True) == (shipped / "b.json").resolve()
    with pytest.raises(FileRefused, match="output folder"):
        pol.out.write(shipped / "b.json", b"x")


def test_writes_only_under_output_dir(tmp_path: Path) -> None:
    from kgspin_mcp.fsio import FileRefused
    pol = PathPolicy([tmp_path], tmp_path / "out")
    (tmp_path / "out").mkdir(mode=0o700)
    assert pol.out.write(tmp_path / "out" / "runs" / "x", b"1").read_bytes() == b"1"
    with pytest.raises(FileRefused):
        pol.out.write(tmp_path / "other", b"x")
    with pytest.raises(FileRefused):
        pol.out.write(tmp_path / "out" / ".." / "escape", b"x")
    assert not (tmp_path / "other").exists() and not (tmp_path / "escape").exists()


def test_output_dir_must_be_inside_an_allowed_root(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    with pytest.raises(PathRefused, match="not inside an allowed root"):
        PathPolicy([root], tmp_path / "out")


@pytest.mark.parametrize("name,skipped", [(".git", True), ("node_modules", True), ("gold", True),
                                          ("holdout-set", True), ("Sealed_Data", True), ("reports", False)])
def test_skipped_dirs(name: str, skipped: bool) -> None:
    assert is_skipped_dir(name) is skipped
