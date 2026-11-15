"""Dangerous-command detection and the pre-execution approval gate.

Kept free of any agent-SDK imports so the gate can be used by every harness.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

LOG_DIR = Path.home() / "logs" / "keypal"
DANGER_LOG = LOG_DIR / "dangerous-commands.log"
AUDIT_LOG = LOG_DIR / "command-audit.log"

DANGEROUS_PATTERNS = [
    (re.compile(r"\brm\s+(-\S+\s+)*-\S*r"), "recursive delete (rm -r)"),
    (re.compile(r"\bshred\b"), "shred"),
    (re.compile(r"\bdd\s+if="), "disk write (dd)"),
    (re.compile(r"\bmkfs\b"), "filesystem format (mkfs)"),
    (re.compile(r"\bfdisk\b"), "disk partition (fdisk)"),
    (re.compile(r"\bparted\b"), "disk partition (parted)"),
    (re.compile(r">\s*/dev/"), "device write"),
    (re.compile(r"\bchmod\s+(-[^\s]*)?\s*-R\s+(777|000)\b"), "broad permission change"),
    (re.compile(r"\bchown\s+(-[^\s]*)?\s*-R\b"), "recursive ownership change"),
    (re.compile(r"\bkillall\b"), "killall"),
    (re.compile(r"\bpkill\b"), "pkill"),
    (re.compile(r"\breboot\b"), "reboot"),
    (re.compile(r"\bshutdown\b"), "shutdown"),
    (re.compile(r"\bhalt\b"), "halt"),
    (re.compile(r"\binit\s+[06]\b"), "init runlevel change"),
    (re.compile(r"\biptables\s+-F\b"), "firewall flush"),
    (re.compile(r"\bufw\s+disable\b"), "firewall disable"),
    (re.compile(r"(curl|wget)\s+.*\|\s*(ba)?sh"), "remote code execution (curl|sh)"),
    (re.compile(r"\bDROP\s+(DATABASE|TABLE)\b", re.IGNORECASE), "DROP DATABASE/TABLE"),
    (re.compile(r"\bTRUNCATE\b", re.IGNORECASE), "TRUNCATE"),
    (re.compile(r"\bgit\s+push\s+--force\b"), "git force push"),
    (re.compile(r"\bgit\s+reset\s+--hard\b"), "git reset --hard"),
]


def _check_dangerous(command: str) -> str | None:
    """Return a danger label if the command matches any dangerous pattern, else None."""
    for pattern, label in DANGEROUS_PATTERNS:
        if pattern.search(command):
            return label
    return None


def _audit_log(command: str, danger: str | None = None) -> None:
    """Append a Bash command to the audit log (and danger log if flagged)."""
    from datetime import UTC, datetime

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    # Collapse to single line for log readability
    cmd_oneline = command.replace("\n", " \\ ")[:500]

    with AUDIT_LOG.open("a") as f:
        f.write(f"{ts} {cmd_oneline}\n")

    if danger:
        with DANGER_LOG.open("a") as f:
            f.write(f"{ts} [{danger}] {cmd_oneline}\n")


# Callback type: (approval_id, command_preview, danger_label) -> None
ApprovalSender = Callable[[str, str, str], Coroutine[Any, Any, None]]

APPROVAL_TIMEOUT = 60  # seconds to wait for user response


class DangerGate:
    """Pre-execution approval gate for dangerous commands.

    When a dangerous Bash command is detected, the gate sends an inline
    keyboard to the user and waits for Allow or Deny before execution.
    """

    def __init__(self) -> None:
        self._senders: dict[int, ApprovalSender] = {}  # user_id -> send keyboard fn
        self._pending: dict[str, asyncio.Future[bool]] = {}  # approval_id -> future

    def set_sender(self, user_id: int, sender: ApprovalSender) -> None:
        """Register the keyboard sender for a user (set before each reply)."""
        self._senders[user_id] = sender

    def clear_sender(self, user_id: int) -> None:
        """Unregister the sender after reply completes."""
        self._senders.pop(user_id, None)

    async def check(self, user_id: int, approval_id: str, command: str, label: str) -> bool:
        """Send approval keyboard and wait for user response. Returns True to allow."""
        sender = self._senders.get(user_id)
        if not sender:
            return True  # No sender = non-interactive context, allow

        loop = asyncio.get_running_loop()
        future: asyncio.Future[bool] = loop.create_future()
        self._pending[approval_id] = future

        try:
            await sender(approval_id, command, label)
            return await asyncio.wait_for(future, timeout=APPROVAL_TIMEOUT)
        except TimeoutError:
            logger.info("Danger approval timed out for %s (user %d)", label, user_id)
            return False  # Timeout = deny
        except Exception:
            logger.warning("Danger approval failed", exc_info=True)
            return False
        finally:
            self._pending.pop(approval_id, None)

    def resolve(self, approval_id: str, allow: bool) -> bool:
        """Resolve a pending approval (called by the Telegram callback handler)."""
        future = self._pending.get(approval_id)
        if future and not future.done():
            future.set_result(allow)
            return True
        return False


# Module-level singleton — shared between harnesses and Telegram handlers
danger_gate = DangerGate()
