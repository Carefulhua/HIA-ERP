import os
import sqlite3
from contextlib import contextmanager

from config import Config


def get_connection():
    """Get database connection with row_factory and concurrency PRAGMAs set"""
    db_path = Config.DB_PATH
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA journal_mode=WAL')
    conn.execute('PRAGMA foreign_keys=ON')
    conn.execute('PRAGMA busy_timeout=5000')
    return conn


@contextmanager
def transaction():
    """Open a write transaction (BEGIN IMMEDIATE); commit on success, rollback on error, always close."""
    conn = get_connection()
    try:
        conn.execute('BEGIN IMMEDIATE')
        yield conn
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()
