"""Онлайн-навигатор: поиск точек (Nominatim) + маршрут (OSRM).

Интернет нужен один раз — чтобы найти точки и построить линию маршрута.
Дальше всё работает офлайн, как обычный GPX-маршрут. Без сети приложение
продолжает работать полностью офлайн.
"""
from __future__ import annotations

import json
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

from app.core.analytics import haversine_m

NOMINATIM = "https://nominatim.openstreetmap.org"
OSRM = "https://router.project-osrm.org"
OVERPASS_MIRRORS = (
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
)
USER_AGENT = "Ridefolio/1.0 (offline bike computer)"


@dataclass
class Place:
    lat: float
    lon: float
    name: str
    display: str


def _get(url: str, params: Dict[str, str], timeout: float = 12.0) -> dict:
    query = urllib.parse.urlencode(params)
    request = urllib.request.Request(
        f"{url}?{query}",
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def geocode(query: str, limit: int = 5) -> List[Place]:
    """Найти точки по названию: «Москва, Красная площадь»."""
    data = _get(
        f"{NOMINATIM}/search",
        {
            "format": "jsonv2",
            "q": query,
            "limit": str(limit),
            "accept-language": "ru",
        },
    )
    places: List[Place] = []
    for item in data:
        display = item.get("display_name") or ""
        name = item.get("name") or (display.split(",")[0] if display else query)
        try:
            lat = float(item["lat"])
            lon = float(item["lon"])
        except (KeyError, TypeError, ValueError):
            continue
        places.append(Place(lat=lat, lon=lon, name=name, display=display or name))
    return places


def build_route(places: Sequence[Place], profile: str = "bike") -> dict:
    """Построить маршрут через точки. Возвращает координаты и метрики."""
    if len(places) < 2:
        raise ValueError("Нужны минимум две точки")
    coords = ";".join(f"{p.lon:.6f},{p.lat:.6f}" for p in places)
    data = _get(
        f"{OSRM}/route/v1/{profile}/{coords}",
        {"overview": "full", "geometries": "geojson", "steps": "false"},
    )
    if data.get("code") != "Ok" or not data.get("routes"):
        raise ValueError(data.get("message") or "Маршрут не найден")
    route = data["routes"][0]
    geometry = route.get("geometry", {}).get("coordinates", [])
    points = [(float(lat), float(lon)) for lon, lat in geometry]
    if len(points) < 2:
        raise ValueError("Сервис вернул пустой маршрут")
    return {
        "coords": points,
        "distance_m": float(route.get("distance") or 0.0),
        "duration_s": float(route.get("duration") or 0.0),
    }


def _post(url: str, data: str, timeout: float = 12.0) -> dict:
    body = urllib.parse.urlencode({"data": data}).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=body,
        headers={
            "User-Agent": USER_AGENT,
            "Content-Type": "application/x-www-form-urlencoded",
        },
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def _place_rank(kind: str) -> int:
    return {
        "city": 1,
        "town": 2,
        "village": 3,
        "suburb": 4,
        "hamlet": 5,
        "neighbourhood": 5,
    }.get(kind, 4)


def places_in_bounds(
    lat0: float,
    lat1: float,
    lon0: float,
    lon1: float,
    limit: int = 80,
) -> List[Tuple[float, float, str, int]]:
    """Населённые пункты в границах карты (Overpass/OSM) — как подписи в картах.

    Возвращает список (lat, lon, name, rank), где rank меньше — крупнее место.
    """
    query = (
        "[out:json][timeout:10];"
        'node["place"~"^(city|town|village|suburb|hamlet|neighbourhood)$"]'
        f"({lat0:.4f},{lon0:.4f},{lat1:.4f},{lon1:.4f});"
        f"out {int(limit)};"
    )
    data = None
    last_error: Optional[Exception] = None
    for mirror in OVERPASS_MIRRORS:
        try:
            data = _post(mirror, query, timeout=12.0)
            break
        except Exception as ex:  # сервер занят/недоступен — пробуем зеркало
            last_error = ex
    if data is None:
        raise last_error or RuntimeError("Overpass недоступен")
    places: List[Tuple[float, float, str, int]] = []
    for element in data.get("elements", []):
        tags = element.get("tags") or {}
        name = tags.get("name:ru") or tags.get("name")
        lat = element.get("lat")
        lon = element.get("lon")
        if name is None or lat is None or lon is None:
            continue
        places.append(
            (
                float(lat),
                float(lon),
                str(name),
                _place_rank(str(tags.get("place") or "")),
            )
        )
    return places


HIGHWAY_MAJOR = {
    "motorway", "motorway_link", "trunk", "trunk_link",
    "primary", "primary_link", "secondary", "secondary_link",
}
HIGHWAY_MEDIUM = {
    "tertiary", "tertiary_link", "unclassified", "residential",
    "living_street", "road",
}
HIGHWAY_MINOR = {"service"}
HIGHWAY_TRACK = {"track"}
HIGHWAY_PATH = {"path", "footway", "cycleway", "pedestrian", "steps", "bridleway"}


def road_kind(highway: str) -> str:
    """Класс дороги OSM: 'major' | 'medium' | 'minor' | 'track' | 'path'."""
    if highway in HIGHWAY_MAJOR:
        return "major"
    if highway in HIGHWAY_MEDIUM:
        return "medium"
    if highway in HIGHWAY_MINOR:
        return "minor"
    if highway in HIGHWAY_TRACK:
        return "track"
    if highway in HIGHWAY_PATH:
        return "path"
    return "minor"


# --- объекты карты: дома, зелень, вода --------------------------------

_WATER_NATURAL = {"water", "bay", "strait"}
_WATER_WAY = {"river", "stream", "canal", "ditch", "drain", "riverbank"}
_FOREST_LANDUSE = {"forest"}
_GRASS_LANDUSE = {
    "grass", "meadow", "recreation_ground", "village_green",
    "cemetery", "farmland", "orchard", "vineyard",
}
_GREEN_LEISURE = {"park", "garden", "recreation_ground", "pitch", "golf_course"}
_GREEN_NATURAL = {"scrub", "grassland", "heath", "wetland"}


def feature_kind(tags: dict) -> Optional[str]:
    """'building' | 'water' | 'forest' | 'green' | None по тегам OSM."""
    if tags.get("building") or tags.get("building:part"):
        return "building"
    natural = str(tags.get("natural") or "").lower()
    if natural in _WATER_NATURAL or str(tags.get("waterway") or "").lower() in _WATER_WAY:
        return "water"
    if natural == "wood" or str(tags.get("landuse") or "").lower() in _FOREST_LANDUSE:
        return "forest"
    if natural in _GREEN_NATURAL:
        return "green"
    if str(tags.get("landuse") or "").lower() in _GRASS_LANDUSE:
        return "green"
    if str(tags.get("leisure") or "").lower() in _GREEN_LEISURE:
        return "green"
    return None


def features_in_bounds(
    lat0: float,
    lat1: float,
    lon0: float,
    lon1: float,
) -> List[Tuple[str, List[Tuple[float, float]], bool]]:
    """Объекты OSM в кадре: дома, зелень, вода (Overpass).

    Возвращает список ``(kind, [(lat, lon), ...], closed)``; ``closed`` —
    замкнутый ли контур (полигон) или это линия (река, ручей).
    """
    query = (
        "[out:json][timeout:15];"
        "("
        f'way["building"]({lat0:.5f},{lon0:.5f},{lat1:.5f},{lon1:.5f});'
        f'way["building:part"]({lat0:.5f},{lon0:.5f},{lat1:.5f},{lon1:.5f});'
        f'way["natural"~"^(water|bay|strait|wood|scrub|grassland|wetland|heath)$"]'
        f"({lat0:.5f},{lon0:.5f},{lat1:.5f},{lon1:.5f});"
        f'way["landuse"~"^(forest|grass|meadow|recreation_ground|village_green|'
        f'cemetery|farmland|orchard|vineyard)$"]'
        f"({lat0:.5f},{lon0:.5f},{lat1:.5f},{lon1:.5f});"
        f'way["leisure"~"^(park|garden|recreation_ground|pitch|golf_course)$"]'
        f"({lat0:.5f},{lon0:.5f},{lat1:.5f},{lon1:.5f});"
        f'way["waterway"]({lat0:.5f},{lon0:.5f},{lat1:.5f},{lon1:.5f});'
        ");"
        "out geom;"
    )
    data = None
    last_error: Optional[Exception] = None
    for mirror in OVERPASS_MIRRORS:
        try:
            data = _post(mirror, query, timeout=15.0)
            break
        except Exception as ex:  # noqa: BLE001 - пробуем следующий зеркало
            last_error = ex
    if data is None:
        raise last_error or RuntimeError("Overpass недоступен")
    features: List[Tuple[str, List[Tuple[float, float]], bool]] = []
    for element in data.get("elements", []):
        if element.get("type") != "way":
            continue
        kind = feature_kind(element.get("tags") or {})
        if not kind:
            continue
        points: List[Tuple[float, float]] = []
        for node in element.get("geometry") or ():
            lat = node.get("lat")
            lon = node.get("lon")
            if lat is None or lon is None:
                continue
            points.append((float(lat), float(lon)))
        if len(points) < 2:
            continue
        closed = len(points) >= 4 and points[0] == points[-1]
        features.append((kind, points, closed))
    return features



def roads_in_bounds(
    lat0: float,
    lat1: float,
    lon0: float,
    lon1: float,
) -> List[Tuple[str, List[Tuple[float, float]]]]:
    """Дороги OSM в границах кадра (Overpass) — чтобы не ехать «вслепую».

    Возвращает список ``(kind, [(lat, lon), ...])``, где kind —
    'major' | 'medium' | 'minor' | 'track' | 'path'.
    """
    query = (
        "[out:json][timeout:12];"
        'way["highway"]'
        f"({lat0:.5f},{lon0:.5f},{lat1:.5f},{lon1:.5f});"
        "out geom;"
    )
    data = None
    last_error: Optional[Exception] = None
    for mirror in OVERPASS_MIRRORS:
        try:
            data = _post(mirror, query, timeout=12.0)
            break
        except Exception as ex:  # сервер занят/недоступен — пробуем зеркало
            last_error = ex
    if data is None:
        raise last_error or RuntimeError("Overpass недоступен")
    roads: List[Tuple[str, List[Tuple[float, float]]]] = []
    for element in data.get("elements", []):
        if element.get("type") != "way":
            continue
        highway = (element.get("tags") or {}).get("highway")
        if not highway:
            continue
        points: List[Tuple[float, float]] = []
        for node in element.get("geometry") or ():
            lat = node.get("lat")
            lon = node.get("lon")
            if lat is None or lon is None:
                continue
            points.append((float(lat), float(lon)))
        if len(points) >= 2:
            roads.append((road_kind(str(highway)), points))
    return roads


def reverse(lat: float, lon: float) -> Optional[str]:
    """Название населённого пункта рядом с точкой (город/село/район)."""
    try:
        data = _get(
            f"{NOMINATIM}/reverse",
            {
                "format": "jsonv2",
                "lat": f"{lat:.6f}",
                "lon": f"{lon:.6f}",
                "zoom": "13",
                "accept-language": "ru",
            },
            timeout=8.0,
        )
    except Exception:
        return None
    address = data.get("address") or {}
    for key in ("city", "town", "village", "hamlet", "municipality", "county", "state"):
        value = address.get(key)
        if value:
            return value
    return data.get("name")


def _sample_by_distance(
    coords: Sequence[Tuple[float, float]], spacing_m: float = 20000.0, max_points: int = 7
) -> List[Tuple[float, float]]:
    """Точки вдоль линии маршрута примерно через каждые spacing_m."""
    picked: List[Tuple[float, float]] = []
    if not coords:
        return picked
    acc = 0.0
    next_at = spacing_m * 0.5
    prev = coords[0]
    for lat, lon in coords[1:]:
        acc += haversine_m(prev[0], prev[1], lat, lon)
        prev = (lat, lon)
        if acc >= next_at and len(picked) < max_points:
            picked.append((lat, lon))
            next_at += spacing_m
    return picked


def locality_labels(
    coords: Sequence[Tuple[float, float]],
    start_name: Optional[str] = None,
    end_name: Optional[str] = None,
    spacing_m: float = 20000.0,
    max_labels: int = 7,
) -> List[Tuple[float, float, str]]:
    """Подписи городов и местности: старт, финиш и точки вдоль маршрута."""
    labels: List[Tuple[float, float, str]] = []
    used: set[str] = set()
    if start_name and coords:
        labels.append((coords[0][0], coords[0][1], start_name))
        used.add(start_name.strip().lower())
    sampled = _sample_by_distance(coords, spacing_m, max_labels)
    if not sampled and coords:
        # короткий трек: подписываем хотя бы середину
        sampled = [coords[len(coords) // 2]]
    for lat, lon in sampled:
        name = reverse(lat, lon)
        if not name:
            continue
        key = name.strip().lower()
        if key in used:
            continue
        used.add(key)
        labels.append((lat, lon, name))
    if end_name and coords:
        key = end_name.strip().lower()
        if key not in used:
            labels.append((coords[-1][0], coords[-1][1], end_name))
    return labels
