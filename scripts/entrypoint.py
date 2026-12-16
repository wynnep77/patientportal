#!/usr/bin/env python3
"""Container entrypoint.

Guarantees the SQLite database exists on the (shared) data volume before the
app server starts:
  1. If a pre-seeded DB is baked into the image, copy it to the volume (fast).
  2. Otherwise run the full seed pipeline (migrations + CSV import).
A mkdir-based lock makes this safe when several replicas start concurrently;
stale locks (>5 min) are taken over. Then exec() the container command.
"""
import os
import shutil
import subprocess
import sys
import time

DATA_DIR = os.environ.get("PMS_DATA_DIR", "/opt/pms/data")
APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB_PATH = os.path.join(DATA_DIR, "pms.db")
IMAGE_DB = os.path.join(APP_DIR, "data", "pms.db")
LOCK = os.path.join(DATA_DIR, ".seed.lock")


def acquire_lock(timeout: float = 600.0) -> bool:
    deadline = time.time() + timeout
    while True:
        try:
            os.mkdir(LOCK)
            return True
        except FileExistsError:
            try:
                age = time.time() - os.path.getmtime(LOCK)
            except OSError:
                age = 0.0
            if age > 300:
                try:
                    os.rmdir(LOCK)
                except OSError:
                    pass
                continue
            if time.time() > deadline:
                return False
            time.sleep(1)


def release_lock():
    try:
        os.rmdir(LOCK)
    except OSError:
        pass


def ensure_database():
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        os.makedirs(os.path.join(DATA_DIR, "uploads"), exist_ok=True)
    except PermissionError as exc:
        raise SystemExit(
            f"Cannot write to data dir {DATA_DIR} as uid {os.getuid()}: {exc}. "
            "Make the mounted volume writable by this user "
            "(e.g. chown -R 10001:10001, or set fsGroup in Kubernetes)."
        ) from exc
    if os.path.exists(DB_PATH):
        return
    if not acquire_lock():
        for _ in range(180):
            if os.path.exists(DB_PATH):
                return
            time.sleep(1)
        return
    try:
        if os.path.exists(DB_PATH):
            return
        if os.path.exists(IMAGE_DB):
            for suffix in ("", "-wal", "-shm"):
                src = IMAGE_DB + suffix
                if os.path.exists(src):
                    shutil.copy2(src, DB_PATH + suffix)
        else:
            subprocess.run(
                [sys.executable, os.path.join(APP_DIR, "scripts", "seed.py")],
                cwd=APP_DIR, check=True,
            )
    finally:
        release_lock()


def main():
    ensure_database()
    argv = sys.argv[1:]
    if not argv:
        port = os.environ.get("PORT", "8000")
        argv = [sys.executable, "-m", "uvicorn", "app.main:app",
                "--host", "0.0.0.0", "--port", port]
    os.execvpe(argv[0], argv, os.environ)


if __name__ == "__main__":
    main()