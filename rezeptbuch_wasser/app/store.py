"""Own small SQLite database in the add-on's data folder (/data/wasser.db).

Tables: settings (JSON values), strands (calibration per strand), runs and
steps (run protocol; one step = one opening of the valve).
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path

from .config import DEFAULT_STRANDS, STRANDS, validate_config, validate_strand

SCHEMA_VERSION = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS schema_version (version INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS strands (
    name TEXT PRIMARY KEY,
    flow_lpm REAL NOT NULL, dead_s REAL NOT NULL,
    factor REAL NOT NULL, preflow_l REAL NOT NULL,
    updated_at REAL
);
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,            -- dose | probe | manual
    mode TEXT,
    volume_l REAL, target_c REAL,
    status TEXT NOT NULL,          -- running | done | stopped | emergency | no_water | error | locked
    message TEXT,                  -- translation key
    plan TEXT,                     -- JSON
    result TEXT,                   -- JSON
    started_at REAL NOT NULL, finished_at REAL
);
CREATE TABLE IF NOT EXISTS steps (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER NOT NULL REFERENCES runs(id),
    idx INTEGER NOT NULL,
    strand TEXT NOT NULL,
    cmd_s REAL NOT NULL,           -- commanded time (basis for the flow, WD-7)
    status_s REAL,                 -- open→closed per HCU status (check only)
    z0 REAL, z1 REAL,              -- total counter before / after
    litres_raw REAL,               -- counter difference
    litres REAL,                   -- × correction factor = scale litres
    flow_lpm REAL,
    closure TEXT NOT NULL,         -- timer | emergency | stop | manual
    flag TEXT,                     -- no_reading | counter_reset | no_water | outlier | small | reset
    manual_kg REAL,
    valid INTEGER NOT NULL DEFAULT 0,  -- counts for the calibration
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS steps_strand ON steps(strand, valid, id);
"""


class Store:
    def __init__(self, path: str | Path = "/data/wasser.db", clock=time.time):
        self.path = str(path)
        self.clock = clock
        self.lock = threading.RLock()
        self.db = sqlite3.connect(self.path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        with self.lock, self.db:
            self.db.executescript(SCHEMA)
            row = self.db.execute("SELECT version FROM schema_version").fetchone()
            if row is None:
                self.db.execute("INSERT INTO schema_version (version) VALUES (?)", (SCHEMA_VERSION,))
            for name in STRANDS:
                d = DEFAULT_STRANDS[name]
                self.db.execute(
                    "INSERT OR IGNORE INTO strands (name, flow_lpm, dead_s, factor, preflow_l, updated_at)"
                    " VALUES (?, ?, ?, ?, ?, ?)",
                    (name, d["flow_lpm"], d["dead_s"], d["factor"], d["preflow_l"], self.clock()))

    # ---- settings -------------------------------------------------------
    def get_setting(self, key: str, default=None):
        with self.lock:
            row = self.db.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return json.loads(row["value"]) if row else default

    def set_setting(self, key: str, value) -> None:
        with self.lock, self.db:
            self.db.execute("INSERT INTO settings (key, value) VALUES (?, ?)"
                            " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                            (key, json.dumps(value)))

    def config(self) -> dict:
        return validate_config(self.get_setting("config", {}) or {})

    def save_config(self, cfg: dict) -> dict:
        cfg = validate_config(cfg)
        self.set_setting("config", cfg)
        return cfg

    def configured(self) -> bool:
        return self.get_setting("config") is not None

    # ---- lock after runs without reading (WD-9 a) -------------------------
    def no_reading_streak(self) -> int:
        return int(self.get_setting("no_reading_streak", 0) or 0)

    def set_no_reading_streak(self, n: int) -> None:
        self.set_setting("no_reading_streak", int(n))

    def locked(self) -> bool:
        return bool(self.get_setting("locked", False))

    def set_locked(self, value: bool) -> None:
        self.set_setting("locked", bool(value))
        if not value:
            self.set_no_reading_streak(0)

    # ---- strands ----------------------------------------------------------
    def strands(self) -> dict:
        with self.lock:
            rows = self.db.execute("SELECT * FROM strands").fetchall()
        return {r["name"]: {"flow_lpm": r["flow_lpm"], "dead_s": r["dead_s"],
                            "factor": r["factor"], "preflow_l": r["preflow_l"],
                            "updated_at": r["updated_at"]} for r in rows}

    def save_strand(self, name: str, values: dict) -> dict:
        current = {k: v for k, v in self.strands()[name].items() if k != "updated_at"}
        current.update(values or {})
        clean = validate_strand(current, name)
        with self.lock, self.db:
            self.db.execute("UPDATE strands SET flow_lpm = ?, dead_s = ?, factor = ?, preflow_l = ?,"
                            " updated_at = ? WHERE name = ?",
                            (clean["flow_lpm"], clean["dead_s"], clean["factor"], clean["preflow_l"],
                             self.clock(), name))
        return clean

    def measured_counts(self) -> dict:
        with self.lock:
            rows = self.db.execute("SELECT strand, COUNT(*) AS n FROM steps WHERE valid = 1"
                                   " GROUP BY strand").fetchall()
        return {r["strand"]: r["n"] for r in rows}

    def recalc_flow(self, strand: str, avg_runs: int) -> float | None:
        """T6: flow = mean of the last ``avg_runs`` valid steps of the strand."""
        with self.lock:
            rows = self.db.execute("SELECT flow_lpm FROM steps WHERE strand = ? AND valid = 1"
                                   " AND flow_lpm IS NOT NULL ORDER BY id DESC LIMIT ?",
                                   (strand, int(avg_runs))).fetchall()
        if not rows:
            return None
        flow = sum(r["flow_lpm"] for r in rows) / len(rows)
        self.save_strand(strand, {"flow_lpm": round(flow, 4)})
        return flow

    def reset_calibration(self, strand: str) -> None:
        with self.lock, self.db:
            self.db.execute("UPDATE steps SET valid = 0, flag = COALESCE(flag, 'reset')"
                            " WHERE strand = ? AND valid = 1", (strand,))
        d = DEFAULT_STRANDS[strand]
        self.save_strand(strand, {"flow_lpm": d["flow_lpm"], "dead_s": d["dead_s"]})

    # ---- runs and steps ---------------------------------------------------
    def create_run(self, kind: str, mode: str | None, volume: float | None,
                   target: float | None, plan: dict | None) -> int:
        with self.lock, self.db:
            cur = self.db.execute(
                "INSERT INTO runs (kind, mode, volume_l, target_c, status, plan, started_at)"
                " VALUES (?, ?, ?, ?, 'running', ?, ?)",
                (kind, mode, volume, target, json.dumps(plan) if plan else None, self.clock()))
            return cur.lastrowid

    def finish_run(self, run_id: int, status: str, message: str | None = None,
                   result: dict | None = None) -> None:
        with self.lock, self.db:
            self.db.execute("UPDATE runs SET status = ?, message = ?, result = ?, finished_at = ?"
                            " WHERE id = ?",
                            (status, message, json.dumps(result) if result else None,
                             self.clock(), run_id))

    def fail_running(self) -> int:
        """After a restart no run can still be running."""
        with self.lock, self.db:
            cur = self.db.execute("UPDATE runs SET status = 'error', message = 'restart_during_run',"
                                  " finished_at = ? WHERE status = 'running'", (self.clock(),))
            return cur.rowcount

    def add_step(self, run_id: int, **values) -> int:
        cols = ["run_id", "created_at"] + list(values)
        vals = [run_id, self.clock()] + list(values.values())
        with self.lock, self.db:
            cur = self.db.execute(
                f"INSERT INTO steps ({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)})", vals)
            return cur.lastrowid

    def update_step(self, step_id: int, **values) -> None:
        sets = ", ".join(f"{k} = ?" for k in values)
        with self.lock, self.db:
            self.db.execute(f"UPDATE steps SET {sets} WHERE id = ?", list(values.values()) + [step_id])

    def step(self, step_id: int) -> dict | None:
        with self.lock:
            row = self.db.execute("SELECT * FROM steps WHERE id = ?", (step_id,)).fetchone()
        return dict(row) if row else None

    def run(self, run_id: int) -> dict | None:
        with self.lock:
            row = self.db.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
            if not row:
                return None
            steps = self.db.execute("SELECT * FROM steps WHERE run_id = ? ORDER BY idx, id",
                                    (run_id,)).fetchall()
        out = dict(row)
        for key in ("plan", "result"):
            out[key] = json.loads(out[key]) if out[key] else None
        out["steps"] = [dict(s) for s in steps]
        return out

    def runs(self, limit: int = 50) -> list[dict]:
        with self.lock:
            ids = [r["id"] for r in self.db.execute(
                "SELECT id FROM runs ORDER BY id DESC LIMIT ?", (int(limit),)).fetchall()]
        return [self.run(i) for i in ids]
