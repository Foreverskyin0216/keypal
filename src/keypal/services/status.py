"""Human-readable status lines for tool calls."""

from __future__ import annotations

import json
import os


def tool_status(tool_name: str, tool_input_json: str = "") -> str:
    """Build a concise status line from a tool name and partial input."""
    hint = ""
    try:
        data = json.loads(tool_input_json) if tool_input_json else {}
    except json.JSONDecodeError:
        data = {}

    if tool_name in ("Read", "Write", "Edit", "read", "write", "edit"):
        path = data.get("file_path") or data.get("path") or ""
        hint = os.path.basename(path) if path else ""
    elif tool_name in ("Bash", "bash"):
        cmd = data.get("command", "")
        hint = cmd[:40].split("\n")[0] if cmd else ""
    elif tool_name in ("Grep", "Glob", "grep", "glob"):
        hint = data.get("pattern", "")[:30]
    elif tool_name in ("WebSearch", "web_search"):
        hint = data.get("query", "")[:30]
    elif tool_name in ("WebFetch", "webfetch"):
        hint = data.get("url", "")[:40]

    labels = {
        "Read": "~ reading",
        "Write": "~ writing",
        "Edit": "~ editing",
        "Bash": "~ running",
        "Glob": "~ searching",
        "Grep": "~ searching",
        "WebSearch": "~ looking up",
        "WebFetch": "~ fetching",
        "Agent": "~ thinking",
        "Skill": "~ working",
        "read": "~ reading",
        "write": "~ writing",
        "edit": "~ editing",
        "bash": "~ running",
        "glob": "~ searching",
        "grep": "~ searching",
        "web_search": "~ looking up",
        "task": "~ thinking",
        "eval": "~ running",
    }
    label = labels.get(tool_name, f"~ {tool_name}")
    return f"{label} ... {hint}" if hint else f"{label} ..."
