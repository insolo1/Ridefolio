from __future__ import annotations

import sqlite3
from typing import List, Optional

from app.core.analytics import summarize
from app.core.config import DB_PATH, ensure_dirs
from app.core.ride import Ride, RidePoint

SCHEMA = """
CREATE TABLE IF NOT EXISTS rides (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'manual',
    started_at TEXT,
    duration_s REAL DEFAULT 0,
    distance_m REAL DEFAULT 0,
    elevation_gain_m REAL DEFAULT 0,
    avg_speed_kph REAL DEFAULT 0,
    max_speed_kph REAL DEFAULT 0,
    created_at TEXT DEFAULT (datetime('now', 'localtime'))
);
CREATE TABLE IF NOT EXISTS ride_points (
    ride_id INTEGER NOT NULL REFERENCES rides(id) ON DELETE CASCADE,
    idx INTEGER NOT NULL,
    sec REAL DEFAULT 0,
    lat REAL DEFAULT 0,
    lon REAL DEFAULT 0,
    ele REAL DEFAULT 0,
    speed_kph REAL DEFAULT 0,
    dist_m REAL DEFAULT 0,
    PRIMARY KEY (ride_id, idx)
);
"""

RIDES_COLUMNS = (
    "id, name, source, started_at, duration_s, distance_m, "
    "elevation_gain_m, avg_speed_kph, max_speed_kph, created_at"
)


def _connect() -> sqlite3.Connection:
    ensure_dirs()
    con = sqlite3.connect(str(DB_PATH))
    con.execute("PRAGMA foreign_keys = ON")
    return con


class RideDatabase:
    @staticmethod
    def init() -> None:
        con = _connect()
        try:
            con.executescript(SCHEMA)
        finally:
            con.close()

    @staticmethod
    def add_ride(ride: Ride) -> int:
        s = summarize(ride)
        con = _connect()
        try:
            started = (
                ride.started_at.isoformat(sep=" ", timespec="seconds")
                if ride.started_at
                else None
            )
            cur = con.execute(
                "INSERT INTO rides (name, source, started_at, duration_s, distance_m,"
                " elevation_gain_m, avg_speed_kph, max_speed_kph)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    ride.name,
                    ride.source,
                    started,
                    s["duration_s"],
                    s["distance_m"],
                    s["elevation_gain_m"],
                    s["avg_speed_kph"],
                    s["max_speed_kph"],
                ),
            )
            ride_id = int(cur.lastrowid)
            con.executemany(
                "INSERT INTO ride_points (ride_id, idx, sec, lat, lon, ele,"
                " speed_kph, dist_m) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (ride_id, i, p.sec, p.lat, p.lon, p.ele, p.speed, p.dist)
                    for i, p in enumerate(ride.points)
                ],
            )
            con.commit()
            return ride_id
        finally:
            con.close()

    @staticmethod
    def list_rides() -> List[dict]:
        con = _connect()
        try:
            con.row_factory = sqlite3.Row
            rows = con.execute(
                f"SELECT {RIDES_COLUMNS} FROM rides ORDER BY id DESC"
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            con.close()

    @staticmethod
    def load_ride(ride_id: int) -> Optional[Ride]:
        con = _connect()
        try:
            con.row_factory = sqlite3.Row
            row = con.execute(
                f"SELECT {RIDES_COLUMNS} FROM rides WHERE id = ?", (ride_id,)
            ).fetchone()
            if row is None:
                return None
            pts = con.execute(
                "SELECT idx, sec, lat, lon, ele, speed_kph, dist_m"
                " FROM ride_points WHERE ride_id = ? ORDER BY idx",
                (ride_id,),
            ).fetchall()
            ride = Ride(name=row["name"], source=row["source"])
            ride.points = [
                RidePoint(
                    sec=p["sec"],
                    lat=p["lat"],
                    lon=p["lon"],
                    ele=p["ele"],
                    speed=p["speed_kph"],
                    dist=p["dist_m"],
                )
                for p in pts
            ]
            return ride
        finally:
            con.close()

    @staticmethod
    def delete_ride(ride_id: int) -> None:
        con = _connect()
        try:
            con.execute("DELETE FROM rides WHERE id = ?", (ride_id,))
            con.commit()
        finally:
            con.close()

    @staticmethod
    def clear_all() -> None:
        con = _connect()
        try:
            con.execute("DELETE FROM ride_points")
            con.execute("DELETE FROM rides")
            con.commit()
        finally:
            con.close()

    @staticmethod
    def count() -> int:
        con = _connect()
        try:
            return int(con.execute("SELECT COUNT(*) FROM rides").fetchone()[0])
        finally:
            con.close()