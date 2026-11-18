"""Tests for the local whale image catalog."""

from __future__ import annotations

import pytest

from keypal.channels.line.images import list_images, render_catalog, resolve_image
from keypal.config import settings


@pytest.fixture
def image_dir(tmp_path, monkeypatch):
    directory = tmp_path / "whale"
    directory.mkdir()
    (directory / "剛吃飽.png").write_bytes(b"png")
    (directory / "很開心的時候.jpg").write_bytes(b"jpg")
    (directory / "notes.txt").write_text("not an image", encoding="utf-8")
    (directory / ".DS_Store").write_bytes(b"junk")
    monkeypatch.setattr(settings, "line_image_dir", str(directory))
    return directory


def test_list_images_only_supported_files(image_dir) -> None:
    assert list_images() == ["剛吃飽", "很開心的時候"]


def test_render_catalog_has_names_and_usage_note(image_dir) -> None:
    text = render_catalog()

    assert text.startswith("[Whale images]\n")
    assert "- 剛吃飽" in text
    assert "- 很開心的時候" in text
    assert "send_whale_image" in text
    assert "Don't send one every turn" in text


def test_render_catalog_empty_when_directory_missing(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(settings, "line_image_dir", str(tmp_path / "missing"))

    assert list_images() == []
    assert render_catalog() == ""


def test_resolve_image_accepts_stem_and_filename(image_dir) -> None:
    assert resolve_image("剛吃飽") == (image_dir / "剛吃飽.png").resolve()
    assert resolve_image("很開心的時候.jpg") == (image_dir / "很開心的時候.jpg").resolve()


def test_resolve_image_rejects_missing_and_unsupported(image_dir) -> None:
    assert resolve_image("不存在") is None
    assert resolve_image("notes") is None


def test_resolve_image_rejects_path_traversal(image_dir) -> None:
    assert resolve_image("../剛吃飽") is None
    assert resolve_image("subdir/剛吃飽") is None
