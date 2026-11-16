"""Tests for LINE allowed_tools wiring (config -> ChatService -> SDK options)."""

from __future__ import annotations

import importlib

from claude_agent_sdk import ClaudeAgentOptions

import keypal.config as config_mod
import keypal.services.chat as chat_mod


def _reload_config_with_env(monkeypatch, **env):
    for k, v in env.items():
        if v is None:
            monkeypatch.delenv(k, raising=False)
        else:
            monkeypatch.setenv(k, v)
    importlib.reload(config_mod)
    return config_mod.settings


def test_default_locks_to_safe_tool_set(monkeypatch):
    monkeypatch.setenv("TG_BOT_TOKEN", "x")
    s = _reload_config_with_env(monkeypatch, LINE_ALLOWED_TOOLS=None)
    assert s.line_allowed_tool_list == [
        "WebSearch",
        "WebFetch",
        "mcp__keypal_line__react_to_message",
        "mcp__keypal_line__send_whale_image",
        "mcp__keypal_line__create_note",
        "mcp__keypal_line__list_notes",
        "mcp__keypal_line__read_note",
        "mcp__keypal_line__react_note",
        "mcp__keypal_line__delete_note",
        "mcp__keypal_line__list_chat_members",
        "mcp__keypal_line__update_chat_profile",
        "mcp__keypal_line__update_emotion",
        "mcp__keypal_line__open_thread",
    ]


def test_csv_with_whitespace_parsed(monkeypatch):
    monkeypatch.setenv("TG_BOT_TOKEN", "x")
    s = _reload_config_with_env(monkeypatch, LINE_ALLOWED_TOOLS=" WebSearch , Read , Grep ")
    assert s.line_allowed_tool_list == ["WebSearch", "Read", "Grep"]


def test_empty_string_disables_allowlist(monkeypatch):
    monkeypatch.setenv("TG_BOT_TOKEN", "x")
    s = _reload_config_with_env(monkeypatch, LINE_ALLOWED_TOOLS="")
    assert s.line_allowed_tool_list is None


def test_chat_service_threads_allowed_tools(monkeypatch):
    """ChatService(allowed_tools=[...]) should reach ClaudeAgentOptions."""
    captured: dict = {}
    real_init = ClaudeAgentOptions.__init__

    def spy(self, *args, **kwargs):
        captured.update(kwargs)
        real_init(self, *args, **kwargs)

    monkeypatch.setattr(ClaudeAgentOptions, "__init__", spy)

    svc = chat_mod.ChatService(allowed_tools=["WebSearch", "WebFetch"])
    svc._create_client()
    assert captured.get("allowed_tools") == ["WebSearch", "WebFetch"]


def test_chat_service_default_omits_allowed_tools(monkeypatch):
    """Without allowed_tools, the kwarg should NOT be in options at all
    (so the SDK falls back to its default toolset rather than receiving an
    empty/None override)."""
    captured: dict = {}
    real_init = ClaudeAgentOptions.__init__

    def spy(self, *args, **kwargs):
        captured.update(kwargs)
        real_init(self, *args, **kwargs)

    monkeypatch.setattr(ClaudeAgentOptions, "__init__", spy)

    svc = chat_mod.ChatService()  # no allowed_tools
    svc._create_client()
    assert "allowed_tools" not in captured


def test_context_tool_filters(monkeypatch):
    import keypal.channels.line as line_mod

    monkeypatch.setenv("TG_BOT_TOKEN", "x")
    s = _reload_config_with_env(monkeypatch, LINE_ALLOWED_TOOLS=None)
    monkeypatch.setattr(line_mod, "settings", s)

    dm = set(line_mod._line_allowed_tools("dm") or [])
    group = set(line_mod._line_allowed_tools("group") or [])
    square = set(line_mod._line_allowed_tools("square") or [])

    note_tools = {
        "mcp__keypal_line__create_note",
        "mcp__keypal_line__list_notes",
        "mcp__keypal_line__read_note",
        "mcp__keypal_line__react_note",
        "mcp__keypal_line__delete_note",
    }
    thread_tool = "mcp__keypal_line__open_thread"

    assert not note_tools & dm
    assert thread_tool not in dm
    assert note_tools <= group
    assert thread_tool not in group
    assert note_tools <= square
    assert thread_tool in square
