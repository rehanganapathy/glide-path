"""Settings from the environment, with a .env file in the project root as the fallback."""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load_env(path: Path = ROOT / ".env") -> None:
    """Read KEY=value lines. Variables already set in the shell win."""
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        key, eq, value = line.strip().partition("=")
        if eq and not key.startswith("#"):
            os.environ.setdefault(key.removeprefix("export ").strip(), value.strip().strip("'\""))


def require(name: str) -> str:
    value = os.environ.get(name, "")
    if not value or value.endswith("..."):  # empty, or the placeholder from .env.example
        raise SystemExit(f"{name} is not set. Copy .env.example to .env and fill it in.")
    return value
