"""API keys for /mcp. Only SHA-256 hashes are stored."""

import hashlib
import hmac
import os
import secrets
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path


def data_dir():
    return Path(os.environ.get("JEV_DATA_DIR") or Path.home() / ".local/share/jev-ultrafast")


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def digest(key):
    return hashlib.sha256(key.encode()).hexdigest()


class KeyStore:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(self.path.parent, 0o700)
        self.path.touch(mode=0o600, exist_ok=True)
        os.chmod(self.path, 0o600)
        with self.db() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS keys (id TEXT PRIMARY KEY, name TEXT NOT NULL, prefix TEXT NOT NULL,"
                " hash TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL, last_used_at TEXT, revoked_at TEXT)"
            )

    def db(self):
        # One short connection per call: safe across threads. `with` commits; closing() releases the file.
        return _Conn(self.path)

    def create(self, name):
        key = "jev_" + secrets.token_urlsafe(32)
        row = {"id": "k_" + secrets.token_hex(6), "name": name, "prefix": key[:8], "created_at": now()}
        with self.db() as db:
            db.execute(
                "INSERT INTO keys (id, name, prefix, hash, created_at) VALUES (?, ?, ?, ?, ?)",
                (row["id"], name, row["prefix"], digest(key), row["created_at"]),
            )
        return {**row, "key": key}

    def list(self):
        with self.db() as db:
            rows = db.execute(
                "SELECT id, name, prefix, created_at, last_used_at, revoked_at FROM keys ORDER BY created_at, rowid"
            ).fetchall()
        return [dict(r) for r in rows]

    def revoke(self, key_id):
        with self.db() as db:
            return db.execute(
                "UPDATE keys SET revoked_at = ? WHERE id = ? AND revoked_at IS NULL", (now(), key_id)
            ).rowcount > 0

    def verify(self, key):
        if not isinstance(key, str) or not key.startswith("jev_") or len(key) > 200:
            return None
        wanted = digest(key)
        with self.db() as db:
            row = db.execute("SELECT id, hash, revoked_at FROM keys WHERE hash = ?", (wanted,)).fetchone()
            if not row or row["revoked_at"] or not hmac.compare_digest(row["hash"], wanted):
                return None
            db.execute("UPDATE keys SET last_used_at = ? WHERE id = ?", (now(), row["id"]))
            return row["id"]


class _Conn:
    def __init__(self, path):
        self.conn = sqlite3.connect(path, timeout=10)
        self.conn.row_factory = sqlite3.Row

    def __enter__(self):
        return self.conn

    def __exit__(self, kind, *_rest):
        with closing(self.conn):
            self.conn.rollback() if kind else self.conn.commit()
