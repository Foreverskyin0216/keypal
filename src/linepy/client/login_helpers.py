"""High-level login helpers for the LINE client."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import TYPE_CHECKING

from ..storage import BaseStorage, FileStorage
from .base_client import BaseClient
from .exceptions import InternalError

if TYPE_CHECKING:
    from .client import Client

logger = logging.getLogger(__name__)


async def login_with_qr(
    device: str = "DESKTOPWIN",
    version: str | None = None,
    endpoint: str = "legy.line-apps.com",
    storage: BaseStorage | None = None,
    storage_path: str | None = None,
    on_qr_url: Callable[[str], None] | None = None,
    on_pincode: Callable[[str], None] | None = None,
) -> Client:
    """
    Login with QR code.

    Args:
        device: Device type
        version: App version
        endpoint: API endpoint
        storage: Storage implementation (if None, uses FileStorage with storage_path)
        storage_path: Path for FileStorage (default: ./.line_storage.json)
        on_qr_url: Callback for QR code URL
        on_pincode: Callback for pincode

    Returns:
        Logged in Client
    """
    from .client import Client

    # Use FileStorage by default for persistent token storage
    if storage is None:
        storage_file = storage_path or "./.line_storage.json"
        storage = FileStorage(storage_file)

    base = BaseClient(device, version, endpoint, storage)

    # Set up event handler to persist authToken to storage
    async def save_auth_token(token: str) -> None:
        await storage.set("authToken", token)

    base.on("update:authtoken", lambda token: asyncio.create_task(save_auth_token(token)))

    if on_qr_url:
        base.on("qrcall", on_qr_url)
    if on_pincode:
        base.on("pincall", on_pincode)

    await base.login_process.login(qr=True)
    return Client(base)


async def login_with_password(
    email: str,
    password: str,
    device: str = "DESKTOPWIN",
    version: str | None = None,
    endpoint: str = "legy.line-apps.com",
    storage: BaseStorage | None = None,
    storage_path: str | None = None,
    pincode: str | None = None,
    on_pincode: Callable[[str], None] | None = None,
    on_qr_url: Callable[[str], None] | None = None,
    fallback_to_qr: bool = True,
) -> Client:
    """
    Login with email and password.

    Attempts to use a stored refresh token first to avoid repeated logins.
    Falls back to password login if refresh token is unavailable or expired.
    If password login fails with internal error and fallback_to_qr is True,
    will attempt QR code login as final fallback.

    Args:
        email: Email address
        password: Password
        device: Device type
        version: App version
        endpoint: API endpoint
        storage: Storage implementation (if None, uses FileStorage with storage_path)
        storage_path: Path for FileStorage (default: ./.line_storage.json)
        pincode: Constant pincode (optional)
        on_pincode: Callback for pincode
        on_qr_url: Callback for QR code URL (for fallback)
        fallback_to_qr: Whether to fall back to QR login on password failure

    Returns:
        Logged in Client
    """
    from .client import Client

    # Use FileStorage by default for persistent token storage
    if storage is None:
        storage_file = storage_path or "./.line_storage.json"
        storage = FileStorage(storage_file)

    base = BaseClient(device, version, endpoint, storage)

    # Set up event handler to persist authToken to storage
    async def save_auth_token(token: str) -> None:
        await storage.set("authToken", token)

    base.on("update:authtoken", lambda token: asyncio.create_task(save_auth_token(token)))

    if on_pincode:
        base.on("pincall", on_pincode)
    if on_qr_url:
        base.on("qrcall", on_qr_url)

    # Try to load stored auth token first
    stored_auth_token = await storage.get("authToken")
    if stored_auth_token and isinstance(stored_auth_token, str):
        base.auth_token = stored_auth_token

    # Prefer the existing auth token. This avoids a password/pincode login on
    # every restart when the token is still valid.
    if base.auth_token:
        try:
            base.log("login", {"method": "auth_token"})
            await base.login_process.ready()
            base.log("login", {"status": "success", "method": "auth_token"})
            return Client(base)
        except Exception as e:
            logger.warning(f"Stored auth token failed ({e}); trying refresh token")
            base.log("login", {"error": "auth_token_failed", "fallback": "refresh_token"})
            base.auth_token = None

    # Try to refresh token first
    try:
        refresh_token = await storage.get("refreshToken")
        if refresh_token:
            base.log("login", {"method": "refresh_token"})
            await base.auth.try_refresh_token()
            await base.login_process.ready()
            base.log("login", {"status": "success", "method": "refresh_token"})
            return Client(base)
    except Exception as e:
        logger.warning(f"Stored refresh token failed ({e}); falling back to password login")
        base.log("login", {"error": "refresh_failed", "fallback": "password"})
        # Fall through to password login

    # Try password login
    try:
        await base.login_process.login(email=email, password=password, pincode=pincode)
        return Client(base)
    except InternalError as e:
        # Check if this is an internal error (code 20) which often means rate limiting
        error_code = e.data.get("code") if e.data else None
        if error_code == 20 and fallback_to_qr:
            logger.warning("Password login failed (Internal Error - likely rate limited)")
            logger.info("Falling back to QR code login...")
            logger.info("Please scan the QR code with your LINE mobile app.")

            # Fall back to QR login
            if not on_qr_url:
                # Default QR URL handler if none provided (sync callback)
                base.on("qrcall", lambda url: logger.info(f"Scan this QR code URL: {url}"))

            await base.login_process.login(qr=True)
            return Client(base)
        raise


async def login_with_token(
    auth_token: str,
    device: str = "DESKTOPWIN",
    version: str | None = None,
    endpoint: str = "legy.line-apps.com",
    storage: BaseStorage | None = None,
    storage_path: str | None = None,
) -> Client:
    """
    Login with an existing auth token.

    Args:
        auth_token: Auth token
        device: Device type
        version: App version
        endpoint: API endpoint
        storage: Storage implementation (if None, uses FileStorage with storage_path)
        storage_path: Path for FileStorage (default: ./.line_storage.json)

    Returns:
        Logged in Client
    """
    from .client import Client

    # Use FileStorage by default for persistent token storage
    if storage is None:
        storage_file = storage_path or "./.line_storage.json"
        storage = FileStorage(storage_file)

    base = BaseClient(device, version, endpoint, storage)

    # Set up event handler to persist authToken to storage
    async def save_auth_token(token: str) -> None:
        await storage.set("authToken", token)

    base.on("update:authtoken", lambda token: asyncio.create_task(save_auth_token(token)))

    await base.login_process.login(auth_token=auth_token)
    return Client(base)
