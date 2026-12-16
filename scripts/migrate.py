#!/usr/bin/env python3
"""Apply pending SQL migrations from app/migrations/ in order."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.db import run_migrations  # noqa: E402

if __name__ == "__main__":
    applied = run_migrations()
    print("Applied migrations: " + (", ".join(applied) if applied else "(none — already up to date)"))