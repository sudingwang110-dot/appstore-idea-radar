from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Union

from .time_utils import from_iso, scheduled_slot_for, to_iso

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT NOT NULL,
    captured_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL,
    error_text TEXT,
    analysis_status TEXT NOT NULL DEFAULT 'pending',
    analysis_error_text TEXT,
    report_path TEXT,
    rule_version TEXT,
    rules_config_hash TEXT,
    scheduled_slot TEXT,
    is_formal INTEGER NOT NULL DEFAULT 0,
    valid_comparison_count INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    country TEXT NOT NULL,
    chart TEXT NOT NULL,
    chart_scope TEXT NOT NULL DEFAULT 'overall',
    category_id TEXT,
    category_name TEXT,
    price_type TEXT NOT NULL DEFAULT '',
    captured_at TEXT NOT NULL,
    source_updated_at TEXT,
    source_hash TEXT,
    source_url TEXT NOT NULL,
    entry_count INTEGER NOT NULL DEFAULT 0,
    is_stale INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL,
    error_text TEXT,
    UNIQUE(run_id, country, chart)
);

CREATE INDEX IF NOT EXISTS idx_snapshots_market_time
ON snapshots(country, chart, captured_at);

CREATE TABLE IF NOT EXISTS rankings (
    snapshot_id INTEGER NOT NULL REFERENCES snapshots(id) ON DELETE CASCADE,
    app_id TEXT NOT NULL,
    rank INTEGER NOT NULL,
    name TEXT NOT NULL,
    artist_name TEXT,
    release_date TEXT,
    app_url TEXT,
    artwork_url TEXT,
    genres_json TEXT,
    PRIMARY KEY(snapshot_id, app_id),
    UNIQUE(snapshot_id, rank)
);

CREATE INDEX IF NOT EXISTS idx_rankings_app
ON rankings(app_id, snapshot_id);

CREATE TABLE IF NOT EXISTS metadata_observations (
    run_id INTEGER NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    country TEXT NOT NULL,
    app_id TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    version TEXT,
    current_version_release_date TEXT,
    average_user_rating REAL,
    user_rating_count INTEGER,
    primary_genre_name TEXT,
    description TEXT,
    seller_name TEXT,
    price REAL,
    currency TEXT,
    raw_json TEXT,
    PRIMARY KEY(run_id, country, app_id)
);

CREATE INDEX IF NOT EXISTS idx_metadata_app_time
ON metadata_observations(country, app_id, observed_at);

"""


class RadarStore:
    def __init__(self, path: Union[str, Path]) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(str(self.path))
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA foreign_keys = ON")
        self.connection.execute("PRAGMA journal_mode = WAL")
        self.connection.executescript(SCHEMA)
        self.connection.commit()

    def _reconcile_formal_slot(self, scheduled_slot: str) -> Optional[int]:
        """Elect the canonical row for one six-hour slot.

        A newest capture+analysis success wins.  Until such a healthy attempt
        exists, the newest completed attempt remains the formal audit record so
        a completely failed slot is still visible rather than disappearing.
        """
        healthy = self.connection.execute(
            """
            SELECT id FROM runs
            WHERE scheduled_slot = ? AND status = 'success'
              AND analysis_status = 'success'
            ORDER BY captured_at DESC, id DESC LIMIT 1
            """,
            (scheduled_slot,),
        ).fetchone()
        chosen = healthy
        if chosen is None:
            chosen = self.connection.execute(
                """
                SELECT id FROM runs
                WHERE scheduled_slot = ? AND status != 'running'
                  AND analysis_status IN ('success', 'error')
                ORDER BY captured_at DESC, id DESC LIMIT 1
                """,
                (scheduled_slot,),
            ).fetchone()

        self.connection.execute(
            "UPDATE runs SET is_formal = 0 WHERE scheduled_slot = ?",
            (scheduled_slot,),
        )
        if chosen is None:
            return None
        chosen_id = int(chosen["id"])
        self.connection.execute(
            "UPDATE runs SET is_formal = 1 WHERE id = ?",
            (chosen_id,),
        )
        return chosen_id

    def close(self) -> None:
        self.connection.close()

    def __enter__(self) -> "RadarStore":
        return self

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> None:
        if exc_type is None:
            self.connection.commit()
        else:
            self.connection.rollback()
        self.close()

    def begin_run(self, captured_at: datetime, scheduled_slot: Optional[datetime] = None) -> int:
        slot = scheduled_slot or scheduled_slot_for(captured_at)
        cursor = self.connection.execute(
            """
            INSERT INTO runs(started_at, captured_at, status, scheduled_slot, is_formal)
            VALUES (?, ?, ?, ?, 0)
            """,
            (to_iso(captured_at), to_iso(captured_at), "running", to_iso(slot)),
        )
        self.connection.commit()
        return int(cursor.lastrowid)

    def finish_run(
        self, run_id: int, finished_at: datetime, status: str, error_text: Optional[str] = None
    ) -> None:
        self.connection.execute(
            "UPDATE runs SET finished_at = ?, status = ?, error_text = ? WHERE id = ?",
            (to_iso(finished_at), status, error_text, run_id),
        )
        row = self.get_run(run_id)
        if row is not None and row["scheduled_slot"]:
            self._reconcile_formal_slot(str(row["scheduled_slot"]))
        self.connection.commit()

    def finish_analysis(
        self,
        run_id: int,
        status: str,
        error_text: Optional[str] = None,
        report_path: Optional[str] = None,
        rule_version: Optional[str] = None,
        rules_config_hash: Optional[str] = None,
        valid_comparison_count: Optional[int] = None,
    ) -> None:
        self.connection.execute(
            """
            UPDATE runs
            SET analysis_status = ?, analysis_error_text = ?,
                report_path = COALESCE(?, report_path),
                rule_version = COALESCE(?, rule_version),
                rules_config_hash = COALESCE(?, rules_config_hash),
                valid_comparison_count = COALESCE(?, valid_comparison_count)
            WHERE id = ?
            """,
            (
                status,
                error_text,
                report_path,
                rule_version,
                rules_config_hash,
                valid_comparison_count,
                run_id,
            ),
        )
        if status != "running":
            row = self.get_run(run_id)
            if row is not None and row["scheduled_slot"]:
                self._reconcile_formal_slot(str(row["scheduled_slot"]))
        self.connection.commit()

    def insert_snapshot(
        self,
        run_id: int,
        country: str,
        chart: str,
        captured_at: datetime,
        source_url: str,
        source_updated_at: Optional[str],
        source_hash: Optional[str],
        entries: Sequence[Mapping[str, Any]],
        is_stale: bool,
        status: str = "success",
        error_text: Optional[str] = None,
        chart_scope: str = "overall",
        category_id: Optional[str] = None,
        category_name: Optional[str] = None,
        price_type: Optional[str] = None,
    ) -> int:
        resolved_price_type = price_type
        if not resolved_price_type:
            if chart.endswith("top-free"):
                resolved_price_type = "free"
            elif chart.endswith("top-paid"):
                resolved_price_type = "paid"
            else:
                resolved_price_type = ""
        cursor = self.connection.execute(
            """
            INSERT INTO snapshots(
                run_id, country, chart, chart_scope, category_id, category_name,
                price_type, captured_at, source_updated_at, source_hash,
                source_url, entry_count, is_stale, status, error_text
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                country,
                chart,
                chart_scope,
                category_id,
                category_name,
                resolved_price_type,
                to_iso(captured_at),
                source_updated_at,
                source_hash,
                source_url,
                len(entries),
                int(is_stale),
                status,
                error_text,
            ),
        )
        snapshot_id = int(cursor.lastrowid)
        if entries:
            self.connection.executemany(
                """
                INSERT INTO rankings(
                    snapshot_id, app_id, rank, name, artist_name, release_date,
                    app_url, artwork_url, genres_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        snapshot_id,
                        str(entry["app_id"]),
                        int(entry["rank"]),
                        str(entry["name"]),
                        entry.get("artist_name"),
                        entry.get("release_date"),
                        entry.get("app_url"),
                        entry.get("artwork_url"),
                        json.dumps(entry.get("genres", []), ensure_ascii=False),
                    )
                    for entry in entries
                ],
            )
        self.connection.commit()
        return snapshot_id

    def insert_failed_snapshot(
        self,
        run_id: int,
        country: str,
        chart: str,
        captured_at: datetime,
        source_url: str,
        error_text: str,
        chart_scope: str = "overall",
        category_id: Optional[str] = None,
        category_name: Optional[str] = None,
        price_type: Optional[str] = None,
    ) -> int:
        return self.insert_snapshot(
            run_id=run_id,
            country=country,
            chart=chart,
            captured_at=captured_at,
            source_url=source_url,
            source_updated_at=None,
            source_hash=None,
            entries=[],
            is_stale=False,
            status="error",
            error_text=error_text,
            chart_scope=chart_scope,
            category_id=category_id,
            category_name=category_name,
            price_type=price_type,
        )

    def latest_successful_snapshot(
        self, country: str, chart: str, before: Optional[datetime] = None
    ) -> Optional[sqlite3.Row]:
        sql = "SELECT * FROM snapshots WHERE country = ? AND chart = ? AND status = 'success'"
        params: List[Any] = [country, chart]
        if before is not None:
            sql += " AND captured_at < ?"
            params.append(to_iso(before))
        sql += " ORDER BY captured_at DESC, id DESC LIMIT 1"
        return self.connection.execute(sql, params).fetchone()

    def snapshots_for_run(self, run_id: int) -> List[sqlite3.Row]:
        return list(
            self.connection.execute(
                "SELECT * FROM snapshots WHERE run_id = ? ORDER BY country, chart", (run_id,)
            ).fetchall()
        )

    def get_run(self, run_id: int) -> Optional[sqlite3.Row]:
        return self.connection.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()

    def first_successful_snapshot_time(self) -> Optional[datetime]:
        row = self.connection.execute(
            "SELECT MIN(captured_at) AS captured_at FROM snapshots WHERE status = 'success'"
        ).fetchone()
        return from_iso(row["captured_at"]) if row and row["captured_at"] else None

    def rankings_for_snapshot(self, snapshot_id: int) -> Dict[str, sqlite3.Row]:
        rows = self.connection.execute(
            "SELECT * FROM rankings WHERE snapshot_id = ? ORDER BY rank", (snapshot_id,)
        ).fetchall()
        return {str(row["app_id"]): row for row in rows}

    def find_reference_snapshot(
        self,
        country: str,
        chart: str,
        current_at: datetime,
        hours_ago: int,
        tolerance_hours: float,
    ) -> Optional[sqlite3.Row]:
        target = current_at - timedelta(hours=hours_ago)
        lower = target - timedelta(hours=tolerance_hours)
        upper = target + timedelta(hours=tolerance_hours)
        rows = self.connection.execute(
            """
            SELECT * FROM snapshots
            WHERE country = ? AND chart = ? AND status = 'success' AND is_stale = 0
              AND captured_at >= ? AND captured_at <= ? AND captured_at < ?
            ORDER BY captured_at DESC, id DESC
            """,
            (country, chart, to_iso(lower), to_iso(upper), to_iso(current_at)),
        ).fetchall()
        if not rows:
            return None
        return min(
            rows,
            key=lambda row: abs((from_iso(row["captured_at"]) - target).total_seconds()),
        )

    def save_metadata_observations(
        self,
        run_id: int,
        country: str,
        observed_at: datetime,
        observations: Iterable[Mapping[str, Any]],
    ) -> None:

        self.connection.executemany(
            """
            INSERT OR REPLACE INTO metadata_observations(
                run_id, country, app_id, observed_at, version, current_version_release_date,
                average_user_rating, user_rating_count, primary_genre_name, description,
                seller_name, price, currency
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    run_id,
                    country,
                    str(item["app_id"]),
                    to_iso(observed_at),
                    item.get("version"),
                    item.get("current_version_release_date"),
                    item.get("average_user_rating"),
                    item.get("user_rating_count"),
                    item.get("primary_genre_name"),
                    item.get("description"),
                    item.get("seller_name"),
                    item.get("price"),
                    item.get("currency"),
                )
                for item in observations
            ],
        )
        self.connection.commit()

    def metadata_for_run(self, run_id: int, country: str) -> Dict[str, sqlite3.Row]:
        rows = self.connection.execute(
            "SELECT * FROM metadata_observations WHERE run_id = ? AND country = ?",
            (run_id, country),
        ).fetchall()
        return {str(row["app_id"]): row for row in rows}

    def metadata_near(
        self,
        country: str,
        app_id: str,
        target: datetime,
        tolerance_hours: float = 4.0,
    ) -> Optional[sqlite3.Row]:
        lower = target - timedelta(hours=tolerance_hours)
        upper = target + timedelta(hours=tolerance_hours)
        rows = self.connection.execute(
            """
            SELECT * FROM metadata_observations
            WHERE country = ? AND app_id = ? AND observed_at >= ? AND observed_at <= ?
            """,
            (country, app_id, to_iso(lower), to_iso(upper)),
        ).fetchall()
        if not rows:
            return None
        return min(
            rows,
            key=lambda row: abs((from_iso(row["observed_at"]) - target).total_seconds()),
        )
