"""Host-side Mermaid renderer used by the bashkit custom builtin."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import shutil
import tempfile
from pathlib import Path

logger = logging.getLogger(__name__)

MAX_SOURCE_CHARS = 20_000
MAX_RENDER_SECONDS = 120.0
CACHE_DIR = Path.home() / ".keypal" / "generated" / "mermaid"
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def _command(source: Path, output: Path) -> list[str]:
    mmdc = shutil.which("mmdc")
    if mmdc:
        return [mmdc, "-i", str(source), "-o", str(output), "--size", "2000", "-b", "white", "-q"]
    npx = shutil.which("npx")
    if npx:
        return [
            npx,
            "-y",
            "@mermaid-js/mermaid-cli@latest",
            "-i",
            str(source),
            "-o",
            str(output),
            "--size",
            "2000",
            "-b",
            "white",
            "-q",
        ]
    raise RuntimeError("Mermaid renderer not found; install mmdc or Node.js/npx.")


async def render_mermaid_png(source: str) -> bytes:
    """Render Mermaid source to PNG bytes, caching by content hash."""
    source = source.strip()
    if not source:
        raise ValueError("Mermaid source is empty.")
    if len(source) > MAX_SOURCE_CHARS:
        raise ValueError(f"Mermaid source is too long ({len(source)} > {MAX_SOURCE_CHARS} characters).")

    digest = hashlib.sha256(source.encode("utf-8")).hexdigest()
    cached = CACHE_DIR / f"{digest}.png"
    if cached.is_file():
        data = await asyncio.to_thread(cached.read_bytes)
        if data.startswith(_PNG_MAGIC):
            return data

    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="keypal-mermaid-") as tmp:
        source_path = Path(tmp) / "diagram.mmd"
        output_path = Path(tmp) / "diagram.png"
        await asyncio.to_thread(source_path.write_text, source, "utf-8")
        command = _command(source_path, output_path)
        proc = await asyncio.create_subprocess_exec(
            *command,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            _stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=MAX_RENDER_SECONDS)
        except TimeoutError:
            proc.kill()
            await proc.wait()
            raise RuntimeError(f"Mermaid rendering timed out after {MAX_RENDER_SECONDS:.0f}s.") from None

        if proc.returncode != 0:
            detail = stderr.decode(errors="replace").strip()[-1000:] or "unknown renderer error"
            raise RuntimeError(f"Mermaid rendering failed: {detail}")
        data = await asyncio.to_thread(output_path.read_bytes)
        if not data.startswith(_PNG_MAGIC):
            raise RuntimeError("Mermaid renderer did not produce a PNG.")

    await asyncio.to_thread(cached.write_bytes, data)
    return data
