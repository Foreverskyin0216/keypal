"""Pytest bootstrap.

`keypal.config.settings` is instantiated at import time and requires
``TG_BOT_TOKEN``. Tests never contact Telegram, so provide a dummy value
before any test module imports the config.
"""

import os

os.environ.setdefault("TG_BOT_TOKEN", "test")
