from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sources (
  source_id TEXT PRIMARY KEY,
  provenance_json TEXT,
  raw_text TEXT,
  source_type TEXT,
  trust_level TEXT,
  url TEXT,
  title TEXT,
  text TEXT,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS actions (
  action_id TEXT PRIMARY KEY,
  action_type TEXT NOT NULL,
  platform TEXT NOT NULL,
  state TEXT NOT NULL,
  mode TEXT NOT NULL,
  idempotency_key TEXT NOT NULL,
  envelope_json TEXT NOT NULL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS action_events (
  event_id INTEGER PRIMARY KEY AUTOINCREMENT,
  action_id TEXT NOT NULL,
  from_state TEXT,
  to_state TEXT NOT NULL,
  event_type TEXT NOT NULL,
  actor TEXT NOT NULL,
  payload_json TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS adapter_results (
  action_id TEXT PRIMARY KEY,
  adapter TEXT NOT NULL,
  remote_id TEXT,
  result_json TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS inspirations (
  inspiration_id TEXT PRIMARY KEY,
  source_id TEXT NOT NULL,
  text TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS memory_items (
  memory_id TEXT PRIMARY KEY,
  source_ids_json TEXT NOT NULL,
  path TEXT NOT NULL,
  confidence TEXT NOT NULL,
  retention_class TEXT NOT NULL,
  allowed_retrieval_sinks_json TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS agent_tasks (
  task_id TEXT PRIMARY KEY,
  action_id TEXT NOT NULL,
  agent_name TEXT,
  channel_id TEXT,
  target_channel TEXT,
  repo TEXT,
  status TEXT NOT NULL,
  transcript_json TEXT DEFAULT '[]',
  transcript TEXT DEFAULT '',
  result_summary TEXT DEFAULT '',
  timeout_seconds INTEGER DEFAULT 1800,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS adapter_readiness (
  adapter TEXT PRIMARY KEY,
  docs_reviewed INTEGER NOT NULL DEFAULT 0,
  scopes_documented INTEGER NOT NULL DEFAULT 0,
  mocked_tests_passed INTEGER NOT NULL DEFAULT 0,
  dry_run_preview_passed INTEGER NOT NULL DEFAULT 0,
  policy_wired INTEGER NOT NULL DEFAULT 0,
  rate_limits_configured INTEGER NOT NULL DEFAULT 0,
  idempotency_tests_passed INTEGER NOT NULL DEFAULT 0,
  manual_live_enable INTEGER NOT NULL DEFAULT 0,
  reviewed_url TEXT,
  reviewed_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS unique_completed_live_idempotency ON actions(idempotency_key) WHERE mode = 'live' AND state = 'completed';
INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES (1, strftime('%Y-%m-%dT%H:%M:%SZ','now'));
"""


def connect_database(path: str | Path) -> sqlite3.Connection:
    db_path = Path(path)
    if str(db_path) != ":memory:":
        db_path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(db_path)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    con.execute("PRAGMA journal_mode=WAL")
    return con


def migrate_database(path: str | Path) -> None:
    con = connect_database(path)
    try:
        con.executescript(SCHEMA)
        con.commit()
    finally:
        con.close()
