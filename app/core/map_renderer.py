from __future__ import annotations

import math
from typing import List, Optional, Tuple

import numpy as np

import matplotlib

try:
    if not matplotlib.rcParams["backend"] or matplotlib.rcParams["backend"] == "agg":
        matplotlib.use("Agg")
except Exception:
    pass

import matplotlib.pyplot as plt
from matplotlib.colors import LinearSegmentedColormap

from app.core.config import COLORS, DATA_DIR, HOME
from app.core.database import RideDatabase
from app.core.map_labels import draw_place_labels

MAP_PREVIEW_PATH = DATA_DIR / "map_preview.png"

HEAT_CMAP = LinearSegmentedColormap.from_list(
    "ridefolio_heat", ["#1f6feb", "#ff2d55", "#ffd33d"]
)

MAX_TRACK_POINTS = 1500


def _project(lat: float, lon: float, cos_lat: float) -> Tuple[float, float]:
    return lon * cos_lat, lat


def rides_bounds() -> Optional[Tuple[float, float, float, float]]:
    """Границы всех поездок: (lat0, lat1, lon0, lon1) или None."""
    lats: List[float] = []
    lons: List[float] = []
    for meta in RideDatabase.list_rides():
        ride = RideDatabase.load_ride(meta["id"])
        if not ride:
            continue
        for p in ride.points:
            if p.lat is not None and p.lon is not None:
                lats.append(float(p.lat))
                lons.append(float(p.lon))
    if not lats:
        return None
    return min(lats), max(lats), min(lons), max(lons)


def build_preview(
    out_path=MAP_PREVIEW_PATH,
    size_px: Tuple[int, int] = (1280, 840),
    bins: int = 240,
    palette: dict | None = None,
    places: Optional[List[Tuple]] = None,
) -> Tuple[int, str]:
    """Render the all-rides heat map to a PNG.

    ``palette`` lets the mobile app request the light theme; the desktop
    keeps the default dark one.
    """
    pal = dict(COLORS)
    if palette:
        pal.update(palette)
    light = pal["bg"] != COLORS["bg"]
    grid_color = pal.get("map_grid", "#1b2431") if light else "#1b2431"
    track_color = pal.get("route", "#ff2d55")
    rides = RideDatabase.list_rides()
    polys: List[np.ndarray] = []
    heat_pts: List[Tuple[float, float]] = []
    all_coords: List[Tuple[float, float]] = []

    for meta in rides:
        ride = RideDatabase.load_ride(meta["id"])
        if not ride or len(ride.points) < 2:
            continue
        pts = ride.points[:: max(1, len(ride.points) // MAX_TRACK_POINTS)]
        if pts[-1] is not ride.points[-1]:
            pts = pts + [ride.points[-1]]
        poly = np.array([[p.lat, p.lon] for p in pts])
        polys.append(poly)
        for p in pts:
            heat_pts.append((p.lat, p.lon))
            all_coords.append((p.lat, p.lon))

    if all_coords:
        lats = [c[0] for c in all_coords]
        lons = [c[1] for c in all_coords]
        lat0, lat1 = min(lats), max(lats)
        lon0, lon1 = min(lons), max(lons)
    else:
        lat0 = lat1 = HOME["lat"]
        lon0 = lon1 = HOME["lon"]
    span = max(lat1 - lat0, (lon1 - lon0) * math.cos(math.radians((lat0 + lat1) / 2)), 0.004)
    lat0 -= span * 0.12
    lat1 += span * 0.12
    lon0 -= span * 0.12
    lon1 += span * 0.12

    cos_lat = math.cos(math.radians((lat0 + lat1) / 2.0))
    x0, y0 = _project(lat0, lon0, cos_lat)
    x1, y1 = _project(lat1, lon1, cos_lat)

    fig = plt.figure(figsize=(size_px[0] / 100.0, size_px[1] / 100.0), dpi=100)
    ax = fig.add_subplot(111)
    ax.set_facecolor(pal["bg"])
    ax.axis("off")
    ax.set_xlim(x0, x1)
    ax.set_ylim(y0, y1)
    fig.subplots_adjust(left=0, right=1, top=1, bottom=0)

    grid_step = 0.005
    for lon in np.arange(math.floor(lon0 / grid_step) * grid_step, lon1, grid_step):
        gx = lon * cos_lat
        ax.axvline(gx, color=grid_color, linewidth=0.8)
    for lat in np.arange(math.floor(lat0 / grid_step) * grid_step, lat1, grid_step):
        ax.axhline(lat, color=grid_color, linewidth=0.8)

    if heat_pts:
        xs = [p[1] * cos_lat for p in heat_pts]
        ys = [p[0] for p in heat_pts]
        counts, _, _ = np.histogram2d(
            ys, xs, bins=bins, range=[[y0, y1], [x0, x1]]
        )
        density = np.log1p(counts)
        if density.max() > 0:
            ax.imshow(
                density,
                origin="lower",
                extent=[x0, x1, y0, y1],
                aspect="auto",
                cmap=HEAT_CMAP,
                alpha=0.9,
                interpolation="bilinear",
            )

    for poly in polys:
        ax.plot(
            poly[:, 1] * cos_lat,
            poly[:, 0],
            color=track_color,
            linewidth=1.3,
            alpha=0.65,
            solid_capstyle="round",
        )

    hx, hy = _project(HOME["lat"], HOME["lon"], cos_lat)
    ax.scatter(
        [hx], [hy], s=64,
        color=pal.get("start", "#ffd33d"),
        edgecolors="#FFFFFF" if light else pal["accent"],
        linewidth=2, zorder=5,
    )

    ax.text(
        x0 + (x1 - x0) * 0.02,
        y1 - (y1 - y0) * 0.04,
        f"История поездок: {len(rides)}  ·  офлайн-карта",
        color=pal["muted"],
        fontsize=11,
    )

    if places:
        draw_place_labels(
            ax, places, lat0, lat1, lon0, lon1, cos_lat, pal["bg"]
        )

    out = str(out_path)
    fig.savefig(out, facecolor=pal["bg"])
    plt.close(fig)
    return len(rides), out