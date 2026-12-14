"""Растровые тайлы OpenStreetMap для подложки карты.

На телефоне рисовать дома/дороги векторами через Overpass медленно (и это
упирается в таймауты). Здесь карта собирается из обычных OSM-тайлов:
выглядит как настоящая карта (дома, дороги, парки, вода), быстро, а тайлы
кэшируются на диск — после первого просмотра район работает офлайн.
"""
from __future__ import annotations

import io
import math
import time
import urllib.request
from pathlib import Path

from PIL import Image

TILE_SIZE = 256
# Несколько провайдеров: если один отдаёт 403/недоступен — берём следующий.
# CARTO — цветная подложка с домами/дорогами/подписями, затем OSM.
TILE_PROVIDERS = (
    "https://basemaps.cartocdn.com/rastertiles/voyager/{z}/{x}/{y}.png",
    "https://basemaps.cartocdn.com/light_all/{z}/{x}/{y}.png",
    "https://tile.openstreetmap.org/{z}/{x}/{y}.png",
    "https://maps.wikimedia.org/osm-intl/{z}/{x}/{y}.png",
    "https://a.tile.opentopomap.org/{z}/{x}/{y}.png",
)
USER_AGENT = "Ridefolio/1.0 (bike computer; offline navigation)"
MAX_TILES = 40


def _lonlat_to_px(lat: float, lon: float, z: int) -> tuple[float, float]:
    """Мировые пиксели Web Mercator для точки на зуме z."""
    n = 2 ** z
    x = (lon + 180.0) / 360.0 * n * TILE_SIZE
    lat_r = math.radians(max(-85.0, min(85.0, lat)))
    y = (
        1.0
        - math.log(math.tan(lat_r) + 1.0 / math.cos(lat_r)) / math.pi
    ) / 2.0 * n * TILE_SIZE
    return x, y


def _tile_span(lat0: float, lat1: float, lon0: float, lon1: float, z: int):
    x0, y0 = _lonlat_to_px(lat1, lon0, z)  # верх-лево
    x1, y1 = _lonlat_to_px(lat0, lon1, z)  # низ-право
    return x0, y0, x1, y1


def _choose_zoom(
    lat0: float, lat1: float, lon0: float, lon1: float, width: int, height: int
) -> int:
    """Наибольший зум, чтобы картинка была детальной, а тайлов — не слишком много."""
    for z in range(18, 2, -1):
        x0, y0, x1, y1 = _tile_span(lat0, lat1, lon0, lon1, z)
        tx0, ty0 = int(x0 // TILE_SIZE), int(y0 // TILE_SIZE)
        tx1, ty1 = int(x1 // TILE_SIZE), int(y1 // TILE_SIZE)
        count = (tx1 - tx0 + 1) * (ty1 - ty0 + 1)
        if count <= MAX_TILES and (x1 - x0) >= width * 0.75:
            return z
    return 3


def _get_tile(z: int, x: int, y: int, cache_dir: Path) -> Image.Image | None:
    path = cache_dir / f"{z}_{x}_{y}.png"
    if path.is_file():
        try:
            with Image.open(path) as img:
                return img.convert("RGB")
        except Exception:
            pass
    for url in TILE_PROVIDERS:
        try:
            request = urllib.request.Request(
                url.format(z=z, x=x, y=y),
                headers={"User-Agent": USER_AGENT, "Accept": "image/png,image/*"},
            )
            with urllib.request.urlopen(request, timeout=4.0) as response:
                data = response.read()
            if not data:
                continue
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
            except Exception:
                pass
            with Image.open(io.BytesIO(data)) as img:
                return img.convert("RGB")
        except Exception:
            continue
    return None


def build_basemap(
    lat0: float,
    lat1: float,
    lon0: float,
    lon1: float,
    width: int,
    height: int,
    cache_dir: str | Path,
    max_tiles: int = MAX_TILES,
    time_budget: float = 8.0,
) -> Image.Image | None:
    """Собрать подложку карты (lat0<lat1, lon0<lon1) размером width×height.

    Возвращает PIL.Image или None, если ни один тайл не удалось получить
    (нет интернета и кэша) — тогда рендер нарисует светлый фон с сеткой.
    Ограничена по времени ``time_budget`` секунд, чтобы карта не «висела».
    """
    if lat1 <= lat0 or lon1 <= lon0:
        return None
    started = time.monotonic()
    cache = Path(cache_dir)
    z = _choose_zoom(lat0, lat1, lon0, lon1, width, height)
    x0, y0, x1, y1 = _tile_span(lat0, lat1, lon0, lon1, z)
    tx0, ty0 = int(x0 // TILE_SIZE), int(y0 // TILE_SIZE)
    tx1, ty1 = int(x1 // TILE_SIZE), int(y1 // TILE_SIZE)
    if (tx1 - tx0 + 1) * (ty1 - ty0 + 1) > max_tiles:
        return None

    canvas = Image.new(
        "RGB",
        ((tx1 - tx0 + 1) * TILE_SIZE, (ty1 - ty0 + 1) * TILE_SIZE),
        (233, 235, 238),
    )
    got = False
    for tx in range(tx0, tx1 + 1):
        for ty in range(ty0, ty1 + 1):
            if time.monotonic() - started > time_budget:
                if not got:
                    # не тратим время: ни один тайл ещё не пришёл — отдаём сетку
                    return None
                break
            tile = _get_tile(z, tx, ty, cache)
            if tile is None:
                continue
            canvas.paste(tile, ((tx - tx0) * TILE_SIZE, (ty - ty0) * TILE_SIZE))
            got = True
    if not got:
        return None

    left = int(round(x0 - tx0 * TILE_SIZE))
    top = int(round(y0 - ty0 * TILE_SIZE))
    right = int(round(x1 - tx0 * TILE_SIZE))
    bottom = int(round(y1 - ty0 * TILE_SIZE))
    left = max(0, min(left, canvas.width - 1))
    top = max(0, min(top, canvas.height - 1))
    right = max(left + 1, min(right, canvas.width))
    bottom = max(top + 1, min(bottom, canvas.height))
    crop = canvas.crop((left, top, right, bottom))
    return crop.resize((max(1, width), max(1, height)), Image.BILINEAR)
