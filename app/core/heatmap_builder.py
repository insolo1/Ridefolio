from __future__ import annotations

from typing import List, Tuple

import folium
from folium.plugins import HeatMap

from app.core.config import HEATMAP_PATH, HOME
from app.core.database import RideDatabase
from app.core.ride import RidePoint

DARK_CSS = """
<style>
    html, body { background: #0d1117; margin: 0; padding: 0; }
    .leaflet-container { background: #0d1117; }
    .leaflet-control-attribution {
        background: rgba(13, 17, 23, 0.75);
        color: #8b949e;
        font-size: 10px;
    }
    .leaflet-control-attribution a { color: #58a6ff; }
</style>
"""

LIGHT_CSS = """
<style>
    html, body { background: #F4F6FA; margin: 0; padding: 0; }
    .leaflet-container { background: #F4F6FA; }
    .leaflet-control-attribution {
        background: rgba(255, 255, 255, 0.85);
        color: #667085;
        font-size: 10px;
    }
    .leaflet-control-attribution a { color: #2F6FED; }
</style>
"""

MAX_POINTS_PER_TRACK = 1400


def _sample(points: List[RidePoint], limit: int) -> List[RidePoint]:
    if len(points) <= limit:
        return points
    step = len(points) / limit
    sampled = [points[int(i * step)] for i in range(limit)]
    if sampled[-1] is not points[-1]:
        sampled.append(points[-1])
    return sampled


def build_heatmap(out_path=HEATMAP_PATH, light: bool = False) -> Tuple[int, str]:
    rides = RideDatabase.list_rides()
    tracks: List[List[Tuple[float, float]]] = []
    heat: List[Tuple[float, float, float]] = []
    all_coords: List[Tuple[float, float]] = []

    for meta in rides:
        ride = RideDatabase.load_ride(meta["id"])
        if not ride or len(ride.points) < 2:
            continue
        pts = _sample(ride.points, MAX_POINTS_PER_TRACK)
        coords = [(p.lat, p.lon) for p in pts]
        tracks.append(coords)
        for p in pts:
            heat.append((p.lat, p.lon, 1.0))
            all_coords.append((p.lat, p.lon))

    center = (
        [
            sum(c[0] for c in all_coords) / len(all_coords),
            sum(c[1] for c in all_coords) / len(all_coords),
        ]
        if all_coords
        else [HOME["lat"], HOME["lon"]]
    )

    m = folium.Map(
        location=center,
        zoom_start=12 if not all_coords else 11,
        tiles=None,
        control_scale=True,
    )
    m.get_root().html.add_child(folium.Element(LIGHT_CSS if light else DARK_CSS))

    for coords in tracks:
        folium.PolyLine(
            coords,
            color="#2F6FED" if light else "#ff2d55",
            weight=3,
            opacity=0.55 if light else 0.4,
            smooth_factor=1.2,
        ).add_to(m)

    if heat:
        HeatMap(
            heat,
            radius=11,
            blur=16,
            min_opacity=0.25,
            gradient={0.0: "#1f6feb", 0.4: "#ff2d55", 1.0: "#ffd33d"},
        ).add_to(m)

    folium.CircleMarker(
        [HOME["lat"], HOME["lon"]],
        radius=7,
        color="#ff2d55",
        weight=2,
        fill=True,
        fill_color="#ff2d55",
        fill_opacity=1.0,
        popup="Старт / Дом",
    ).add_to(m)

    if all_coords:
        lats = [c[0] for c in all_coords]
        lons = [c[1] for c in all_coords]
        m.fit_bounds([[min(lats), min(lons)], [max(lats), max(lons)]], padding=(40, 40))

    out = str(out_path)
    m.save(out)
    return len(rides), out