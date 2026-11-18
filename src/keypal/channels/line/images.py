"""Local reaction-image catalog for the LINE channel.

Filenames are the usage descriptions. The catalog is rendered into the prompt
so the model can choose an image only when the moment clearly fits.
"""

from __future__ import annotations

from pathlib import Path

from keypal.config import settings

_ALLOWED_SUFFIXES = (".png", ".jpg", ".jpeg", ".webp")
_PROJECT_ROOT = Path(__file__).resolve().parents[4]


def image_dir() -> Path:
    path = Path(settings.line_image_dir).expanduser()
    if not path.is_absolute():
        path = _PROJECT_ROOT / path
    return path


def list_images() -> list[str]:
    """Return sorted image stems, excluding non-images and hidden files."""
    base = image_dir()
    if not base.is_dir():
        return []
    stems = {
        path.stem
        for path in base.iterdir()
        if path.is_file() and path.suffix.lower() in _ALLOWED_SUFFIXES and not path.name.startswith(".")
    }
    return sorted(stems, key=str.casefold)


def render_catalog() -> str:
    """Render the stable image catalog block, or an empty string."""
    names = list_images()
    if not names:
        return ""
    lines = ["[Whale images]", *[f"- {name}" for name in names]]
    lines.append(
        "(Use images naturally for simple reactions; use send_whale_image with the exact name. "
        "Don't send one every turn.)"
    )
    return "\n".join(lines) + "\n\n"


def resolve_image(name: str) -> Path | None:
    """Resolve a catalog name to a direct child of the image directory."""
    raw = name.strip()
    if not raw:
        return None

    candidate = Path(raw)
    if candidate.name != raw:
        return None

    base = image_dir().resolve()
    if not base.is_dir():
        return None

    filenames = (
        [raw] if candidate.suffix.lower() in _ALLOWED_SUFFIXES else [f"{raw}{suffix}" for suffix in _ALLOWED_SUFFIXES]
    )
    for filename in filenames:
        path = (base / filename).resolve()
        try:
            path.relative_to(base)
        except ValueError:
            continue
        if path.is_file() and path.suffix.lower() in _ALLOWED_SUFFIXES:
            return path
    return None
