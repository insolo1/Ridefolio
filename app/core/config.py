from pathlib import Path

APP_NAME = "Ridefolio"

BASE_DIR = Path(__file__).resolve().parent.parent.parent
DATA_DIR = BASE_DIR / "data"
DB_PATH = DATA_DIR / "rides.db"
HEATMAP_PATH = DATA_DIR / "heatmap.html"

HOME = {"lat": 55.7558, "lon": 37.6173}

FONT_FAMILY = "Segoe UI"

COLORS = {
    "bg": "#000000",
    "card": "#0B0F14",
    "border": "#1A2027",
    "border_hover": "#2A3340",
    "text": "#FFFFFF",
    "muted": "#7A8694",
    "accent": "#FF2D55",
    "accent_hover": "#FF5273",
    "blue": "#4DA6FF",
    "green": "#3FB950",
    "yellow": "#E3B341",
}


def ensure_dirs() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)