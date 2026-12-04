"""SQLite results store for querying audit history."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from .models import CallAudit

SCHEMA = """
CREATE TABLE IF NOT EXISTS call_audits(
  call_id TEXT PRIMARY KEY, agent_id TEXT, agent_version TEXT, started_at TEXT, direction TEXT,
  n_turns INT, duration REAL, risk_score REAL, judged INT, sample_weight REAL, max_severity TEXT,
  n_violations INT, audit_ms REAL);
CREATE TABLE IF NOT EXISTS violations(
  call_id TEXT, invariant_id TEXT, severity TEXT, category TEXT, message TEXT, turn_idx INT,
  evidence TEXT, detector TEXT, confidence REAL);
CREATE INDEX IF NOT EXISTS ix_v_inv ON violations(invariant_id);
CREATE INDEX IF NOT EXISTS ix_c_time ON call_audits(started_at);
"""


class Store:
    def __init__(self, path: str | Path):
        self.db = sqlite3.connect(str(path))
        self.db.executescript(SCHEMA)

    def write(self, audits: list[CallAudit]):
        cur = self.db.cursor()
        cur.executemany("INSERT OR REPLACE INTO call_audits VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)", [
            (a.call_id, a.agent_id, a.agent_version, a.started_at, a.direction, a.n_turns, a.duration,
             a.risk_score, int(a.judged), a.sample_weight, a.max_severity, len(a.violations), a.audit_ms)
            for a in audits])
        ids = [(a.call_id,) for a in audits]
        cur.executemany("DELETE FROM violations WHERE call_id=?", ids)
        cur.executemany("INSERT INTO violations VALUES(?,?,?,?,?,?,?,?,?)", [
            (a.call_id, v.invariant_id, v.severity, v.category, v.message, v.turn_idx, v.evidence, v.detector, v.confidence)
            for a in audits for v in a.violations])
        self.db.commit()

    def query(self, sql: str, params=()):
        return self.db.execute(sql, params).fetchall()
