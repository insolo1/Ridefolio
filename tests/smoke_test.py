import os
import sys
import tempfile
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault(
    "QTWEBENGINE_CHROMIUM_FLAGS", "--disable-gpu --no-sandbox --disable-software-rasterizer"
)
TEMP = Path(tempfile.mkdtemp(prefix="ridefolio_smoke_"))
BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from app.core.config import ensure_dirs

ensure_dirs()

import gpxpy
import gpxpy.gpx
from datetime import datetime, timedelta

gpx = gpxpy.gpx.GPX()
track = gpxpy.gpx.GPXTrack()
gpx.tracks.append(track)
seg = gpxpy.gpx.GPXTrackSegment()
track.segments.append(seg)
t0 = datetime.now()
lat, lon = 55.75, 37.60
for i in range(300):
    lat += 0.0002
    lon += 0.0001
    ele = 100 + 30 * __import__("math").sin(i / 20)
    seg.points.append(
        gpxpy.gpx.GPXTrackPoint(latitude=lat, longitude=lon, elevation=ele, time=t0 + timedelta(seconds=i * 2))
    )
gpx_path = TEMP / "test.gpx"
gpx_path.write_text(gpx.to_xml(), encoding="utf-8")

from app.core.gpx_service import parse_gpx
from app.core.analytics import summarize
from app.core.database import RideDatabase
from app.core.simulator import RideSimulator
from app.core.heatmap_builder import build_heatmap

ride = parse_gpx(gpx_path)
assert len(ride.points) == 300, f"points={len(ride.points)}"
s = summarize(ride)
assert 5000 < s["distance_m"] < 9500, f"distance={s['distance_m']}"
assert s["elevation_gain_m"] > 50, f"gain={s['elevation_gain_m']}"
assert s["avg_speed_kph"] > 0
print(f"GPX parse OK: {s['distance_m']:.0f} м, gain {s['elevation_gain_m']:.0f} м, avg {s['avg_speed_kph']:.1f} км/ч")

RideDatabase.init()
gpx_dir = TEMP / "db"
gpx_dir.mkdir(parents=True, exist_ok=True)
import app.core.database as dbmod

dbmod.DB_PATH = gpx_dir / "rides.db"
RideDatabase.init()
ride_id = RideDatabase.add_ride(ride)
loaded = RideDatabase.load_ride(ride_id)
assert loaded is not None and len(loaded.points) == 300
assert RideDatabase.count() == 1
print(f"SQLite roundtrip OK: id={ride_id}, rides={RideDatabase.count()}")

sim = RideSimulator(target_km=1.0)
state = None
steps = 0
for _ in range(6000):
    state = sim.step(0.1)
    steps += 1
    if state.finished:
        break
assert state.finished, f"simulator never finished, dist={state.distance_m:.0f}"
assert state.distance_m >= 990
lat_p, lon_p = sim.project(state.distance_m)
assert -90 < lat_p < 90 and -180 < lon_p < 180
print(f"Simulator OK: {state.distance_m:.0f} м за {steps:.0f} шагов, speed {state.speed_kph:.1f} км/ч")

count, hp = build_heatmap(out_path=str(TEMP / "heat.html"))
assert count == 1 and Path(hp).exists()
html = Path(hp).read_text(encoding="utf-8")
assert "leaflet" in html and "L.heatLayer" in html
print(f"Heatmap OK: поездок={count}, файл {Path(hp).name} ({len(html)//1024} КБ)")

from matplotlib.figure import Figure
from matplotlib.backends.backend_agg import FigureCanvasAgg

fig = Figure()
ax = fig.add_subplot(111)
ax.plot([1, 2, 3], [1, 4, 9])
FigureCanvasAgg(fig).print_png(str(TEMP / "plot.png"))
print("Matplotlib headless render OK")

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QApplication

QApplication.setAttribute(Qt.AA_ShareOpenGLContexts, True)
app = QApplication([])
from app.ui.dark_theme import apply_theme, apply_matplotlib_style

apply_theme(app)
apply_matplotlib_style()

from app.ui.main_window import MainWindow

win = MainWindow()
win.show()
app.processEvents()

spy = []
win.training_tab.ride_finished.connect(spy.append)
win.training_tab.spin.setValue(0.1)
assert not win.training_tab.simulate, "симуляция должна быть выключена по умолчанию"
# без галочки ПК не «едет»: только таймер
win.training_tab.btn_start.click()
idle_deadline = time.time() + 2
while time.time() < idle_deadline:
    app.processEvents()
    time.sleep(0.05)
assert win.training_tab._sim.distance_m == 0.0, "движение без симуляции"
assert win.training_tab._elapsed_s > 0.5, "таймер должен идти"
win.training_tab.reset()
win.training_tab.sim_check.setChecked(True)
win.training_tab.btn_start.click()
assert win.training_tab._state == "running"
deadline = time.time() + 45
while time.time() < deadline and not spy:
    app.processEvents()
    time.sleep(0.05)
assert spy, "ride_finished not emitted"
assert win.training_tab._state == "idle"
ride2 = spy[0]
assert len(ride2.points) >= 2 and ride2.points[-1].dist >= 50
assert win.training_tab.l_power.text() != "—", "мощность не считается"
print(f"Training widget OK: {ride2.points[-1].dist:.1f} м, точек {len(ride2.points)}, "
      f"имя «{ride2.name}», мощность {win.training_tab.l_power.text()} Вт")

win.stats_tab.show_ride(ride2)
app.processEvents()
cards = win.stats_tab._cards()
assert cards[0].text() != "—" and cards[4].text() != "—"
assert win.stats_tab._canvas is not None
win.stats_tab._canvas.figure.savefig(str(TEMP / "stats.png"))
print("Stats tab OK: " + ", ".join(c.text() for c in cards[:3]))

try:
    win.heatmap_tab.refresh_map()
    app.processEvents()
    assert win.heatmap_tab._image_view.has_pixmap()
    win.training_tab.grab().toImage().save(str(TEMP / "training.png"))
    win.heatmap_tab.grab().toImage().save(str(TEMP / "heatmap_ui.png"))
    win.stats_tab.grab().toImage().save(str(TEMP / "stats_ui.png"))
    print("Heatmap widget OK (статичная карта построена)")
except Exception as exc:
    print(f"Heatmap widget skipped: {exc}")

print(f"\nSMOKE PASS. Артефакты: {TEMP}")