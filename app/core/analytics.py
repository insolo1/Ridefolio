from __future__ import annotations

import bisect
import math
from typing import Dict, List, Optional, Sequence, Tuple

from app.core.ride import Ride, RidePoint

EARTH_RADIUS_M = 6_371_000.0
MOVING_SPEED_THRESHOLD_KPH = 1.0


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlmb = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlmb / 2) ** 2
    return 2 * EARTH_RADIUS_M * math.asin(math.sqrt(a))


def build_series(ride: Ride) -> Tuple[List[float], List[float], List[float]]:
    pts = ride.points
    n = len(pts)
    dists: List[float] = [0.0] * n
    speeds: List[float] = [0.0] * n
    eles: List[float] = [p.ele for p in pts]
    for i in range(1, n):
        a, b = pts[i - 1], pts[i]
        d = haversine_m(a.lat, a.lon, b.lat, b.lon)
        dists[i] = dists[i - 1] + d
        if d > 0:
            dt = max(b.sec - a.sec, 0.1)
            speeds[i] = b.speed if b.speed > 0 else (d / dt) * 3.6
        else:
            speeds[i] = speeds[i - 1]
    grades: List[float] = [0.0] * n
    for i in range(1, n):
        step = dists[i] - dists[i - 1]
        grades[i] = ((eles[i] - eles[i - 1]) / step * 100.0) if step > 0.05 else 0.0
    return dists, speeds, grades


def best_segment(
    points: Sequence[RidePoint], target_m: float
) -> Optional[Dict[str, float]]:
    """Лучший отрезок заданной длины: скорость и границы «с какого по какой км».

    Использует уже посчитанные dist/ sec точки; если их нет — считает по
    haversine. Возвращает словарь с speed_kph, time_s и метрами границ.
    """
    n = len(points)
    if n < 2 or target_m <= 1.0:
        return None
    times = [float(p.sec or 0.0) for p in points]
    if all(p.dist and p.dist > 0.0 for p in points):
        dists = [float(p.dist) for p in points]
    else:
        dists = [0.0] * n
        for i in range(1, n):
            dists[i] = dists[i - 1] + haversine_m(
                points[i - 1].lat, points[i - 1].lon,
                points[i].lat, points[i].lon,
            )
    best: Optional[Dict[str, float]] = None
    for i in range(1, n):
        start_d = dists[i] - target_m
        if start_d < dists[0]:
            continue
        j = bisect.bisect_left(dists, start_d)
        if j <= 0:
            continue
        d0, d1 = dists[j - 1], dists[j]
        if d1 - d0 < 1e-9:
            continue
        frac = (start_d - d0) / (d1 - d0)
        t_start = times[j - 1] + frac * (times[j] - times[j - 1])
        seg_t = times[i] - t_start
        if seg_t <= 0.0:
            continue
        speed = target_m / seg_t * 3.6
        if best is None or speed > best["speed_kph"]:
            best = {
                "target_m": float(target_m),
                "speed_kph": speed,
                "time_s": seg_t,
                "start_m": start_d,
                "end_m": dists[i],
                "start_sec": t_start,
                "end_sec": times[i],
            }
    return best


def summarize(ride: Ride) -> Dict[str, float]:
    dists, speeds, _ = build_series(ride)
    pts = ride.points
    n = len(pts)
    total_m = dists[-1] if n else 0.0
    duration_s = pts[-1].sec - pts[0].sec if n > 1 else 0.0
    moving_s = 0.0
    for i in range(1, n):
        dt = pts[i].sec - pts[i - 1].sec
        if dt > 0 and speeds[i] > MOVING_SPEED_THRESHOLD_KPH:
            moving_s += dt
    gain = 0.0
    loss = 0.0
    for i in range(1, n):
        d = pts[i].ele - pts[i - 1].ele
        if d > 0:
            gain += d
        else:
            loss -= d
    smoothed = [0.0] * n
    for i in range(n):
        lo = max(0, i - 2)
        hi = min(n, i + 3)
        window = speeds[lo:hi]
        smoothed[i] = sum(window) / len(window)
    total_m = max(total_m, 0.0)
    return {
        "distance_m": total_m,
        "duration_s": max(duration_s, 0.0),
        "moving_s": moving_s,
        "avg_speed_kph": (total_m / moving_s * 3.6) if moving_s > 0 else 0.0,
        "max_speed_kph": max(smoothed) if smoothed else 0.0,
        "elevation_gain_m": gain,
        "elevation_loss_m": loss,
    }


def format_duration(seconds: float) -> str:
    s = int(max(0.0, round(seconds)))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h}:{m:02d}:{sec:02d}"