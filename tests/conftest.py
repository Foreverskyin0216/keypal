"""Pytest bootstrap.

`keypal.config.settings` is instantiated at import time and requires
``TG_BOT_TOKEN``. Tests never contact Telegram, so provide a dummy value
before any test module imports the config.
"""

import os

import pytest

os.environ.setdefault("TG_BOT_TOKEN", "test")

from keypal.services import (
    chat_profile,  # noqa: E402
    daily_rhythm,  # noqa: E402
    emotion,  # noqa: E402
)
from keypal.services.chat_profile import ProfileStore  # noqa: E402
from keypal.services.daily_rhythm import RhythmStore  # noqa: E402


@pytest.fixture(autouse=True)
def _isolate_profile_store(tmp_path, monkeypatch):
    """Keep every test away from ~/.keypal/*.json."""
    monkeypatch.setattr(chat_profile, "PROFILE_STORE", ProfileStore(tmp_path / "chat_profiles.json"))
    monkeypatch.setattr(daily_rhythm, "_STORE", RhythmStore(tmp_path / "daily_rhythm.json"))
    monkeypatch.setattr(emotion, "_STORE", emotion.EmotionStore(tmp_path / "emotion.json"))
