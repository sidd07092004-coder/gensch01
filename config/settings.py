"""Centralised, validated application settings.

All sensitive / environment-dependent configuration lives here.  Import this
module instead of scattering ``os.environ.get(...)`` calls across the codebase.

On **first import** the module validates that required variables are set and
fail-fast with a clear error message if not.
"""

from __future__ import annotations

import os
import sys
from typing import List

from dotenv import load_dotenv

load_dotenv()  # ensure .env is loaded before reading os.environ


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _require(key: str) -> str:
    """Return ``os.environ[key]`` or abort with a clear message."""
    val = os.environ.get(key)
    if not val:
        print(
            f"\n❌  FATAL: environment variable '{key}' is not set.\n"
            f"       Add it to your .env file or export it in your shell.\n",
            file=sys.stderr,
        )
        sys.exit(1)
    return val


def _optional(key: str, default: str) -> str:
    return os.environ.get(key, default)


# ---------------------------------------------------------------------------
# JWT / Security
# ---------------------------------------------------------------------------

SECRET_KEY: str = _require("SECRET_KEY")

JWT_ALGORITHM: str = "HS256"
JWT_EXPIRY_HOURS: int = int(_optional("JWT_EXPIRY_HOURS", "8"))

# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------

DATABASE_URL: str = _require("DATABASE_URL")

# ---------------------------------------------------------------------------
# CORS
# ---------------------------------------------------------------------------

_raw_origins: str = _optional(
    "CORS_ORIGINS",
    # Dev-safe default: allow local dev servers
    "http://localhost:3000,http://localhost:5173,http://127.0.0.1:3000,http://127.0.0.1:5173,http://10.2.22.108:1002",
)
CORS_ORIGINS: List[str] = [o.strip() for o in _raw_origins.split(",") if o.strip()]

# ---------------------------------------------------------------------------
# Seed / Admin
# ---------------------------------------------------------------------------

SEED_ADMIN_EMAIL: str = _optional("SEED_ADMIN_EMAIL", "admin@ekdant.edu")
SEED_ADMIN_PASSWORD: str = _require("SEED_ADMIN_PASSWORD")
SEED_ADMIN_PHONE: str = _optional("SEED_ADMIN_PHONE", "8287597581")
