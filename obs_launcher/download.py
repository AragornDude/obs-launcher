"""Streaming HTTPS downloads with SHA256 verification and cancellation (stdlib only)."""

from __future__ import annotations

import hashlib
import threading
import time
import urllib.request
from pathlib import Path
from typing import Callable, Optional

from . import __version__
from .util import LauncherError, human_size

USER_AGENT = f"obs-launcher/{__version__}"
CHUNK = 1 << 20

ProgressFn = Callable[[int, Optional[int]], None]


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(CHUNK), b""):
            h.update(block)
    return h.hexdigest()


def fetch_bytes(url: str, timeout: float = 20.0) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def download(
    url: str,
    dest: Path,
    expected_sha256: Optional[str] = None,
    log: Callable[[str], None] = print,
    cancel: Optional[threading.Event] = None,
    progress: Optional[ProgressFn] = None,
) -> str:
    """Download url -> dest, verifying SHA256 when given. Returns the hex digest."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    h = hashlib.sha256()
    log(f"Downloading {url}")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp, open(part, "wb") as out:
            total = resp.headers.get("Content-Length")
            total_i = int(total) if total and total.isdigit() else None
            done, last_report = 0, 0.0
            while True:
                if cancel is not None and cancel.is_set():
                    raise LauncherError("Cancelled.")
                chunk = resp.read(CHUNK)
                if not chunk:
                    break
                out.write(chunk)
                h.update(chunk)
                done += len(chunk)
                if progress:
                    progress(done, total_i)
                now = time.monotonic()
                if now - last_report > 2.0:
                    last_report = now
                    pct = f" ({100 * done / total_i:.0f}%)" if total_i else ""
                    log(f"  {human_size(done)}{' / ' + human_size(total_i) if total_i else ''}{pct}")
    except LauncherError:
        part.unlink(missing_ok=True)
        raise
    except Exception as exc:  # network errors, HTTP errors
        part.unlink(missing_ok=True)
        raise LauncherError(f"Download failed: {exc}") from exc

    digest = h.hexdigest()
    if expected_sha256 and digest.lower() != expected_sha256.lower():
        part.unlink(missing_ok=True)
        raise LauncherError(f"SHA256 mismatch for {url}\n  expected {expected_sha256}\n  got      {digest}")
    part.replace(dest)
    log(f"Downloaded {human_size(dest.stat().st_size)}" + (" (SHA256 verified)" if expected_sha256 else " (no SHA256 in manifest)"))
    return digest
