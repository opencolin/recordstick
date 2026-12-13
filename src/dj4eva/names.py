"""The server's name, settings and folders. It was called DJ4EVA, so the old names still work."""
import os
from pathlib import Path


def env(name: str, default: str | None = None) -> str | None:
    """RECORDSTICK_<name>, or the older DJ4EVA_<name>."""
    return os.environ.get(f"RECORDSTICK_{name}") or os.environ.get(f"DJ4EVA_{name}") or default


def home() -> Path:
    """~/recordstick, or ~/DJ4EVA if that already exists and ~/recordstick doesn't (so old backups stay found)."""
    new, old = Path("~/recordstick").expanduser(), Path("~/DJ4EVA").expanduser()
    return old if old.exists() and not new.exists() else new
