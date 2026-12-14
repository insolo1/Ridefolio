"""Export finished rides to physical files.

  * .gpx  — full track (lat/lon/elevation/time/speed), Strava/Garmin ready.
  * .json — final report (averages, zones, climbs, suffer score...).
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import List
from xml.sax.saxutils import escape

from app.core.ride import Ride

GPX_HEADER = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<gpx version="1.1" creator="Ridefolio" '
    'xmlns="http://www.topografix.com/GPX/1/1" '
    'xmlns:gpxtpx="http://www.garmin.com/xmlschemas/TrackPointExtension/v1" '
    'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
    'xsi:schemaLocation="http://www.topografix.com/GPX/1/1 '
    'http://www.topografix.com/GPX/1/1/gpx.xsd">\n'
)

KPH_TO_MPS = 1.0 / 3.6


def _fmt_ts(ts: datetime) -> str:
    """GPX timestamps must be UTC ISO-8601."""
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return ts.astimezone(timezone.utc).isoformat(timespec="seconds").replace(
        "+00:00", "Z"
    )


def write_gpx(ride: Ride, out_path: Path | str) -> Path:
    """Write the track as GPX 1.1. Returns the output path."""
    out = Path(out_path)
    name = escape(ride.name or "Ridefolio ride")
    start = ride.started_at or (ride.points[0].ts if ride.points else None)

    with out.open("w", encoding="utf-8") as f:
        f.write(GPX_HEADER)
        if start is not None:
            f.write(f"  <metadata><time>{_fmt_ts(start)}</time></metadata>\n")
        f.write("  <trk>\n")
        f.write(f"    <name>{name}</name>\n")
        f.write("    <trkseg>\n")
        for p in ride.points:
            ts = p.ts if p.ts is not None else start
            f.write(
                f'      <trkpt lat="{p.lat:.7f}" lon="{p.lon:.7f}">\n'
                f"        <ele>{p.ele:.2f}</ele>\n"
            )
            if ts is not None:
                f.write(f"        <time>{_fmt_ts(ts)}</time>\n")
            if p.speed > 0.0:
                f.write(
                    f"        <extensions><gpxtpx:TrackPointExtension>"
                    f"<gpxtpx:speed>{p.speed * KPH_TO_MPS:.3f}</gpxtpx:speed>"
                    f"</gpxtpx:TrackPointExtension></extensions>\n"
                )
            f.write("      </trkpt>\n")
        f.write("    </trkseg>\n")
        f.write("  </trk>\n")
        f.write("</gpx>\n")
    return out


def write_json_report(report: dict, out_path: Path | str) -> Path:
    """Write the final report as pretty JSON. Returns the output path."""
    out = Path(out_path)
    out.write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return out


def export_ride(
    ride: Ride,
    report: dict,
    out_dir: Path | str,
    base_name: str | None = None,
) -> List[Path]:
    """Write both files into out_dir. Returns [gpx_path, json_path]."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    if not base_name:
        base_name = datetime.now().strftime("ridefolio_%Y%m%d_%H%M%S")
    gpx = write_gpx(ride, out / f"{base_name}.gpx")
    jsn = write_json_report(report, out / f"{base_name}.json")
    return [gpx, jsn]
