from __future__ import annotations

from pathlib import Path

import gpxpy

from app.core.ride import Ride, RidePoint


def parse_gpx(path: str | Path) -> Ride:
    path = Path(path)
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        gpx = gpxpy.parse(fh)

    tracks = [t for t in gpx.tracks if t.segments]
    if not tracks:
        raise ValueError("В файле GPX нет треков с точками")

    raw: list = []
    for seg in tracks[0].segments:
        raw.extend(seg.points)
    if not raw:
        raise ValueError("В треке нет точек")

    first_time = next((p.time for p in raw if p.time is not None), None)
    ride = Ride(name=path.stem, source="gpx", started_at=first_time)
    prev_ele = raw[0].elevation if raw[0].elevation is not None else 0.0
    for idx, p in enumerate(raw):
        if p.time is not None:
            sec = (p.time - first_time).total_seconds() if first_time else float(idx)
        else:
            sec = float(idx)
        ele = p.elevation if p.elevation is not None else prev_ele
        prev_ele = ele
        ride.points.append(
            RidePoint(sec=sec, lat=p.latitude, lon=p.longitude, ele=ele)
        )
    if len(ride.points) < 2:
        raise ValueError("В треке слишком мало точек")
    return ride