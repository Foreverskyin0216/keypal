"""Keep the canonical env docs in sync with Settings."""

from __future__ import annotations

from pathlib import Path

from keypal.config import Settings

ROOT = Path(__file__).resolve().parents[1]


def test_env_example_lists_every_setting() -> None:
    fields = {name.upper() for name in Settings.model_fields}
    text = (ROOT / ".env.example").read_text(encoding="utf-8")

    missing = sorted(field for field in fields if field not in text)
    assert not missing, f".env.example is missing: {', '.join(missing)}"


def test_omp_env_table_lists_every_setting() -> None:
    fields = {name.upper() for name in Settings.model_fields}
    text = (ROOT / ".omp" / "AGENTS.md").read_text(encoding="utf-8")

    missing = sorted(field for field in fields if field not in text)
    assert not missing, f".omp/AGENTS.md is missing: {', '.join(missing)}"
