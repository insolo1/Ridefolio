"""Подписи местности на картах в стиле Google Maps.

Используется рендерами карт (мобильные графики, live-карта навигатора,
превью тепловой карты). Текст рисуется с обводкой (halo), размер зависит
от ранга населённого пункта: город → посёлок → село → район.
"""
from __future__ import annotations

from typing import Optional, Sequence, Tuple

# ранг -> (размер шрифта, жирный)
RANK_STYLE = {
    1: (11.0, True),   # city
    2: (9.5, True),    # town
    3: (8.5, False),   # village
    4: (8.0, False),   # suburb
    5: (7.5, False),   # hamlet / neighbourhood
}
PLACE_RANK = {
    "city": 1,
    "town": 2,
    "village": 3,
    "suburb": 4,
    "hamlet": 5,
    "neighbourhood": 5,
}


def _luminance(color: str) -> float:
    """Грубая яркость HEX-цвета (0 — тёмный, 1 — светлый)."""
    value = (color or "").strip().lstrip("#")
    if len(value) == 8:  # ARGB
        value = value[2:]
    if len(value) != 6:
        return 0.0
    try:
        r = int(value[0:2], 16) / 255.0
        g = int(value[2:4], 16) / 255.0
        b = int(value[4:6], 16) / 255.0
    except ValueError:
        return 0.0
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def text_colors(background: str) -> Tuple[str, str]:
    """(цвет текста, цвет обводки) под фон карты."""
    if _luminance(background) > 0.6:
        return "#1B1F27", "#FFFFFF"
    return "#EAEFF7", "#0A0D11"


def draw_place_labels(
    ax,
    places: Optional[Sequence[Tuple]],
    lat0: float,
    lat1: float,
    lon0: float,
    lon1: float,
    cos_lat: float,
    background: str,
    max_labels: int = 28,
    min_gap_ratio: float = 0.045,
) -> None:
    """Нарисовать названия местности как в картах.

    ``places`` — список ``(lat, lon, name)`` или ``(lat, lon, name, rank)``.
    Подписи сортируются по рангу, слишком близкие друг к другу пропускаются.
    """
    import matplotlib.patheffects as path_effects

    if not places:
        return
    text_color, halo = text_colors(background)
    lat_span = max(1e-9, lat1 - lat0)
    lon_span = max(1e-9, lon1 - lon0)

    prepared = []
    for entry in places:
        if len(entry) < 3:
            continue
        lat, lon, name = float(entry[0]), float(entry[1]), str(entry[2])
        rank = int(entry[3]) if len(entry) > 3 else 3
        if not name or not (lat0 <= lat <= lat1 and lon0 <= lon <= lon1):
            continue
        prepared.append((rank, lat, lon, name))
    if not prepared:
        return
    prepared.sort(key=lambda item: item[0])

    kept: list = []
    for rank, lat, lon, name in prepared:
        too_close = any(
            abs(lat - k_lat) < lat_span * min_gap_ratio
            and abs(lon - k_lon) < lon_span * min_gap_ratio
            for _, k_lat, k_lon, _ in kept
        )
        if too_close:
            continue
        kept.append((rank, lat, lon, name))
        if len(kept) >= max_labels:
            break

    for rank, lat, lon, name in kept:
        size, bold = RANK_STYLE.get(rank, RANK_STYLE[3])
        text = ax.text(
            lon * cos_lat,
            lat,
            name,
            color=text_color,
            fontsize=size,
            fontweight="bold" if bold else "normal",
            ha="center",
            va="center",
            zorder=14,
        )
        text.set_path_effects(
            [path_effects.withStroke(linewidth=2.6, foreground=halo)]
        )
