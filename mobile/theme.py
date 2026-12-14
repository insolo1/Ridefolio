"""Тема Ridefolio Mobile — тёмный спортивный UI.

Глубокий угольный фон, стеклянные карточки, неоновый лайм.
Единая палитра для интерфейса Flet и для PNG-рендера карт/графиков.
"""
from __future__ import annotations

COLORS = {
    # поверхности
    "bg": "#0D0D0D",
    "card": "#161A1F",
    "card2": "#1C2128",
    "glass": "#171B21",
    "border": "#262C34",
    "border_hover": "#3A424E",
    "shadow": "#000000",
    # текст
    "text": "#F2F5F8",
    "muted": "#8B95A3",
    # акценты
    "accent": "#C6FF3D",
    "accent_hover": "#D6FF70",
    "blue": "#4DA3FF",
    "green": "#5CE65C",
    "yellow": "#FFD60A",
    # карта (night style)
    "map_bg": "#101318",
    "map_grid": "#1E242C",
    "map_road": "#252B34",
    "road_major": "#5A667A",
    "road_medium": "#414B5A",
    "road_minor": "#343D49",
    "road_track": "#5C4E33",
    "road_path": "#303846",
    "route": "#00B34A",
    "route_done": "#8A93A0",
    "ghost": "#FF9F0A",
    "start": "#2E7D32",
    "finish": "#E53935",
    "my": "#1A73E8",
    "me": "#FFD400",
}

# Светлая карта (как Google/Яндекс): дома, парки, вода и дороги разных
# цветов — чтобы на фоне были видны объекты, а не сплошная темнота.
MAP = {
    "bg": "#E9EBEE",
    "building": "#D5D9DF",
    "building_edge": "#C2C7CF",
    "green": "#CDE6C6",
    "forest": "#B7DCAE",
    "grass": "#D6EBCB",
    "water": "#AFD4F0",
    "water_edge": "#9BC6E8",
    "road_casing": "#FFFFFF",
    "road_major": "#F5C842",
    "road_medium": "#FFFFFF",
    "road_minor": "#FFFFFF",
    "road_track": "#E6D8BC",
    "road_path": "#EDE0D3",
}

CHART_BG = "#0D0D0D"
CHART_GRID = "#1E242C"
CHART_AXIS = "#333B45"
