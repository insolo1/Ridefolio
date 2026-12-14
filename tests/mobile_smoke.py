from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import app.core.config as cfg

tmp = Path(tempfile.mkdtemp(prefix="ridefolio_mobile_smoke_"))
cfg.DATA_DIR = tmp
cfg.DB_PATH = tmp / "rides.db"

import app.core.database as db

db.DB_PATH = cfg.DB_PATH
db.RideDatabase.init()

from mobile.session import GpsFix, RideSession
from mobile.engine import RideEngine, climb_category, power_series
from mobile.exporter import export_ride, write_gpx, write_json_report
from mobile.charts import (
    render_elevation_chart,
    render_gradient_histogram,
    render_power_chart,
    render_rides_distance,
    render_rides_speed,
    render_speed_chart,
)
from datetime import datetime, timedelta

M_PER_DEG_LAT = 111320.0


def make_ride(engine, segments, t0=None):
    t = t0 or datetime(2026, 8, 11, 10, 0, 0)
    lat, lon = 55.75, 37.60
    for dur_s, speed_kph, alt_delta in segments:
        for i in range(dur_s):
            lat += (speed_kph / 3.6) / M_PER_DEG_LAT
            t += timedelta(seconds=1)
            engine.add_fix(
                lat=lat, lon=lon, ele=100.0 + alt_delta * (i + 1) / dur_s,
                ts=t, speed_ms=speed_kph / 3.6, accuracy_m=5.0,
            )


# 0) Инкрементальный движок
eng = RideEngine(target_m=5000)
make_ride(eng, [(300, 30.0, 0.0), (120, 0.0, 0.0)])
s0 = eng.snapshot()
assert 290 <= s0["moving_s"] <= 312, s0["moving_s"]
assert 108 <= s0["stopped_s"] <= 130, s0["stopped_s"]
assert s0["distance_m"] > 2000

eng2 = RideEngine(target_m=50000)
make_ride(eng2, [(600, 30.0, 0.0)])
assert 28 < eng2.snapshot()["fastest_km_speed_kph"] < 31.5, "fastest km"

eng3 = RideEngine(target_m=50000)
make_ride(eng3, [(600, 15.0, 112.0), (600, 30.0, -112.0), (600, 15.0, 112.0)])
eng3.finalize_climbs()
assert len(eng3.climbs) == 2, [c.category for c in eng3.climbs]
assert eng3.climbs[0].category == "Cat 2" and eng3.climbs[1].category == "HC"
assert climb_category(7.0, 2000) == "HC" and climb_category(4.5, 2500) == "Cat 2"

eng4 = RideEngine(target_m=50000)
make_ride(eng4, [(60, 10.0, 0.0), (60, 30.0, 0.0), (60, 12.0, 0.0)])
assert eng4.snapshot()["coasting_s"] > 8, "coasting"

eng5 = RideEngine(target_m=50000)
make_ride(eng5, [(300, 25.0, 0.0)])
assert eng5.elev_gain_m < 5.0, "шум высоты не должен засчитываться"

report = eng3.build_report()
assert report["suffer_score"] > 0 and len(report["climbs"]) == 2
print(f"engine: moving {s0['moving_s']:.0f}s, fastest km "
      f"{eng2.snapshot()['fastest_km_speed_kph']:.1f}, climbs "
      f"{[c.category for c in eng3.climbs]}, suffer {report['suffer_score']}")

# 1) Симуляционный режим
s = RideSession(target_km=1.0, use_gps=False)
s.begin()
assert s.started and not s.finished
for _ in range(600):
    s.tick(1.0)
st = s.state()
assert s.finished, "симуляция не доехала до цели"
assert st["distance_m"] >= s.sim.target_m * 0.99
assert st["speed_kph"] > 0
assert st["avg_kph"] > 0
assert st["elapsed_s"] > 100
assert len(s.points) >= 100
print(f"sim: {st['distance_m']/1000:.3f} км, avg {st['avg_kph']:.1f} км/ч, "
      f"+{st['elev_gain_m']:.0f} м, {len(s.points)} точек")

# 1b) Навигатор: езда по загруженному маршруту без GPS
from app.core.ride import RidePoint  # noqa: E402
from mobile.session import RouteFollower  # noqa: E402

route_pts = [
    RidePoint(lat=55.75 + i * 0.0002, lon=37.60, ele=100.0 + i * 0.5, sec=float(i))
    for i in range(200)
]
r = RideSession(target_km=5.0, use_gps=False)
length = r.set_route(route_pts)
assert r.route is not None and length > 3000, length
r.begin()
for _ in range(120):
    r.tick(1.0)
st = r.state()
assert st["route_active"] and st["route_left_m"] < st["route_length_m"]
assert st["distance_m"] > 500, st["distance_m"]
assert 0.0 < st["route_progress"] < 1.0
last_lat, last_lon, _ = r.route.sample(r.route.length_m)
assert abs(last_lat - route_pts[-1].lat) < 1e-9
assert abs(r.route.grade_at(100.0)) > 0.0
# доезжаем до конца маршрута — заезд завершается сам
for _ in range(2000):
    if r.finished:
        break
    r.tick(1.0)
assert r.finished, "навигатор не финиширует на конце маршрута"
assert r.state()["route_left_m"] < 1.0
print(f"route: {st['distance_m']:.0f} м из {length:.0f} м, "
      f"осталось {st['route_left_m']:.0f} м")

# 2) GPS-режим с искусственными фиксами
g = RideSession(target_km=1.0, use_gps=True)
g.begin()
lat, lon = 55.75, 37.60
for i in range(120):
    lat += 0.00005
    g.tick(1.0, GpsFix(lat=lat, lon=lon, ele=120.0 + i * 0.1, speed_ms=6.0))
st = g.state()
assert st["distance_m"] > 100
assert len(g.points) >= 60
assert g.last_fix_ok
print(f"gps: {st['distance_m']:.0f} м, {len(g.points)} точек")

# 3) Пауза и финиш
p = RideSession(target_km=1.0, use_gps=False)
p.begin()
for _ in range(30):
    p.tick(1.0)
p.paused = True
d1 = p.state()["distance_m"]
for _ in range(30):
    p.tick(1.0)
assert p.state()["distance_m"] == d1, "пауза не останавливает движение"
p.paused = False
ride = p.build_ride()
assert ride.name.startswith("Тренировка")
assert len(ride.points) >= 20
print("pause/finish: ok")

# 4) База данных: сохранение, список, загрузка, удаление
rid = db.RideDatabase.add_ride(ride)
metas = db.RideDatabase.list_rides()
assert len(metas) == 1 and metas[0]["id"] == rid
assert metas[0]["distance_m"] > 0
loaded = db.RideDatabase.load_ride(rid)
assert loaded is not None and len(loaded.points) == len(ride.points)
db.RideDatabase.delete_ride(rid)
assert db.RideDatabase.count() == 0
print("db roundtrip: ok")

# 5) Графики (PNG)
speed_p = tmp / "speed.png"
ele_p = tmp / "ele.png"
grade_p = tmp / "grade.png"
render_speed_chart(ride, speed_p)
render_elevation_chart(ride, ele_p)
render_gradient_histogram(ride, grade_p)
assert speed_p.stat().st_size > 1000 and ele_p.stat().st_size > 1000
assert grade_p.stat().st_size > 1000, "гистограмма уклонов"
# график со своим рекордом: подсветка отрезка «с какого по какой км»
speed_rec = tmp / "speed_rec.png"
render_speed_chart(ride, speed_rec, record_m=300.0)
assert speed_rec.stat().st_size > 1000
# карта с подписями местности (как в картах)
from mobile.charts import render_ride_map  # noqa: E402

map_lab = tmp / "map_labels.png"
render_ride_map(
    ride, map_lab,
    labels=[(ride.points[0].lat, ride.points[0].lon, "Тест-город", 1)],
)
assert map_lab.stat().st_size > 1000
metas = [{"distance_m": 5000.0, "avg_speed_kph": 22.5}, {"distance_m": 8000.0, "avg_speed_kph": 19.0}]
b1 = tmp / "bars.png"
b2 = tmp / "line.png"
render_rides_distance(metas, b1)
render_rides_speed(metas, b2)
assert b1.stat().st_size > 1000 and b2.stat().st_size > 1000
empty = tmp / "empty.png"
render_rides_distance([], empty)
assert empty.stat().st_size > 1000
print("charts png: ok")

# 6) Экспорт GPX + JSON
out_dir = tmp / "export"
gpx_p, json_p = export_ride(ride, p.build_report(), out_dir, "test_ride")
assert gpx_p.exists() and json_p.exists()
gpx_txt = gpx_p.read_text(encoding="utf-8")
assert gpx_txt.startswith("<?xml") and "<trkpt" in gpx_txt
assert "<time>" in gpx_txt and "<ele>" in gpx_txt
assert gpx_txt.count("<trkpt") == len(ride.points)

rep = json.loads(json_p.read_text(encoding="utf-8"))
assert rep["distance_m"] > 0 and "climbs" in rep and "suffer_score" in rep
assert rep["points_count"] == len(ride.points)
print(f"export: {gpx_p.name} ({gpx_p.stat().st_size} B), {json_p.name}")

# 7) Мощность (Вт), NP, рекорды 1/5/10 км + свой рекорд
pw = RideEngine(target_m=50000)
make_ride(pw, [(660, 30.0, 0.0)])  # ровная дорога, 30 км/ч, 5.5 км
st = pw.snapshot()
assert st["power_w"] > 60, f"на 30 км/ч по ровной нужно >60 Вт, есть {st['power_w']}"
assert st["power_30s_w"] > 40
assert st["np_w"] > 40
recs = st["records"]
assert 27 < recs[1000]["speed_kph"] < 31.5, recs
assert 27 < recs[5000]["speed_kph"] < 31.5, recs
assert recs[10000]["speed_kph"] == 0.0, "10 км ещё не наезжано"
# свой рекорд на 500 м: с какого по какой км
pw_rec = RideEngine(target_m=50000)
pw_rec.set_record_distance(500.0)
make_ride(pw_rec, [(660, 30.0, 0.0)])
rec500 = pw_rec.snapshot()["records"].get(500.0, {})
assert rec500.get("speed_kph", 0) > 27, rec500
assert 0.0 < rec500["start_m"] < rec500["end_m"], rec500
from app.core.analytics import best_segment  # noqa: E402

seg = best_segment(pw_rec.points, 500.0)
assert seg is not None and 27 < seg["speed_kph"] < 31.5, seg
assert seg["end_m"] > 500.0 and seg["start_m"] > 0.0
print(f"custom record: 500 м — {rec500['speed_kph']:.1f} км/ч, "
      f"с {rec500['start_m']/1000:.2f} по {rec500['end_m']/1000:.2f} км")
rep = pw.build_report()
assert rep["avg_power_w"] > 40 and rep["max_power_w"] > 60 and rep["np_w"] > 40
roundtrip = json.loads(json.dumps(rep))
assert roundtrip["records"]["1000"]["speed_kph"] > 27  # JSON-ключи строковые

# стоящий райдер → 0 Вт
pw2 = RideEngine(target_m=50000)
t0 = datetime(2026, 8, 11, 10, 0, 0)
for i in range(12):
    pw2.add_fix(
        lat=55.75, lon=37.60, ele=100.0,
        ts=t0 + timedelta(seconds=i), speed_ms=0.0, accuracy_m=3.0,
    )
assert pw2.snapshot()["power_w"] == 0.0

# тяжёлый райдер мощнее на подъёме
def climb_power(rider_kg: float) -> float:
    e = RideEngine(target_m=50000)
    e.set_mass(rider_kg=rider_kg, bike_kg=13)
    make_ride(e, [(60, 15.0, 30.0)])
    return e.snapshot()["power_w"]

assert climb_power(120) > climb_power(50) + 20, "вес должен влиять на мощность"

# power_series: реплей точек даёт ту же кривую
series = power_series(pw.points)
assert len(series) == len(pw.points), f"{len(series)} != {len(pw.points)}"
assert max(series) > 50
print(f"power: {st['power_w']:.0f} Вт, NP {st['np_w']:.0f} Вт, рекорды "
      f"{recs[1000]['speed_kph']:.1f}/{recs[5000]['speed_kph']:.1f} км/ч")

# 8) Ghost Mode: быстрее/медленнее прошлой поездки
ghost_engine = RideEngine(target_m=50000)
make_ride(ghost_engine, [(600, 20.0, 0.0)])  # призрак: 20 км/ч

def race_ghost(speed_kph: float):
    s = RideSession(target_km=5.0, use_gps=True)
    s.begin()
    s.set_ghost(ghost_engine.points)
    lat, lon = 55.75, 37.60
    for _ in range(120):
        lat += (speed_kph / 3.6) / M_PER_DEG_LAT
        s.tick(1.0, GpsFix(lat=lat, lon=lon, ele=100.0, speed_ms=speed_kph / 3.6))
    return s.state()

fast = race_ghost(30.0)
assert fast["ghost_active"] and fast["ghost_total_s"] > 0
assert fast["ghost_gap_s"] is not None and fast["ghost_gap_s"] < -30, fast
slow = race_ghost(10.0)
assert slow["ghost_gap_s"] > 30, slow
print(f"ghost: быстрее {fast['ghost_gap_s']:.0f} с, медленнее {slow['ghost_gap_s']:.0f} с")

# 8b) Динамический призрак: старт гонки в любой момент заезда
def mid_race(user_speed: float, start_at_s: int, race_s: int):
    s = RideSession(target_km=5.0, use_gps=True)
    s.begin()
    s.set_ghost(ghost_engine.points)  # призрак: 20 км/ч
    lat, lon = 55.75, 37.60
    for _ in range(start_at_s):
        lat += (user_speed / 3.6) / M_PER_DEG_LAT
        s.tick(1.0, GpsFix(lat=lat, lon=lon, ele=100.0, speed_ms=user_speed / 3.6))
    assert s.start_ghost_now(), "призрак не стартовал"
    for _ in range(race_s):
        lat += (user_speed / 3.6) / M_PER_DEG_LAT
        s.tick(1.0, GpsFix(lat=lat, lon=lon, ele=100.0, speed_ms=user_speed / 3.6))
    st = s.state()
    return st, s.race_phrase()

mid_fast, phr_fast = mid_race(30.0, 300, 60)  # старт с 5-й минуты, гонка 1 мин
assert mid_fast["ghost_racing"] is True, mid_fast
assert mid_fast["ghost_time_delta_s"] is not None
assert mid_fast["ghost_time_delta_s"] < -15, mid_fast  # 30 km/h vs 20 km/h
assert mid_fast["ghost_distance_delta_m"] > 50, mid_fast
assert phr_fast and "впереди" in phr_fast, phr_fast
mid_slow, phr_slow = mid_race(10.0, 300, 60)
assert mid_slow["ghost_time_delta_s"] > 15, mid_slow
assert mid_slow["ghost_distance_delta_m"] < -50, mid_slow
assert phr_slow and "Отставание" in phr_slow, phr_slow
# призрак стартует от ровной точки: сперва обгон, потом отставание — нельзя,
# но дельта = 0 при той же скорости на старте
mid_tied, _ = mid_race(20.0, 300, 10)
assert abs(mid_tied["ghost_time_delta_s"]) < 2, mid_tied
# старт за пределами профиля призрака — запрещён
s_edge = RideSession(target_km=5.0, use_gps=True)
s_edge.begin()
s_edge.set_ghost(ghost_engine.points)
lat, lon = 55.75, 37.60
for _ in range(620):  # 620 с × 5.56 м/с > 3333 м призрака
    lat += (20.0 / 3.6) / M_PER_DEG_LAT
    s_edge.tick(1.0, GpsFix(lat=lat, lon=lon, ele=100.0, speed_ms=20.0 / 3.6))
assert s_edge.start_ghost_now() is False, "призрак нельзя стартовать позади"
assert s_edge.state()["ghost_racing"] is False
print(f"dynamic ghost: впереди {mid_fast['ghost_time_delta_s']:.0f} с / "
      f"+{mid_fast['ghost_distance_delta_m']:.0f} м, позади "
      f"{mid_slow['ghost_time_delta_s']:.0f} с / "
      f"{mid_slow['ghost_distance_delta_m']:.0f} м")

# 8c) Несколько призраков одновременно
multi = RideSession(target_km=5.0, use_gps=True)
multi.begin()
assert multi.add_ghost(ghost_engine.points, "Быстрый")
assert multi.add_ghost(ghost_engine.points, "Медленный")
assert multi.ghost is not None and len(multi.ghosts) == 2
assert multi.start_ghost_now()
lat, lon = 55.75, 37.60
for _ in range(120):
    lat += (30.0 / 3.6) / M_PER_DEG_LAT
    multi.tick(1.0, GpsFix(lat=lat, lon=lon, ele=100.0, speed_ms=30.0 / 3.6))
st = multi.state()
assert st["ghost_count"] == 2 and len(st["ghost_list"]) == 2, st["ghost_list"]
assert st["ghost_time_delta_s"] < -20, st["ghost_time_delta_s"]
print(f"multi-ghost: {st['ghost_count']} соперника, отставание "
      f"{st['ghost_list'][0]['time_delta_s']:.0f} с")

# 9) Пейсмейкер: точно в темп и отставание
def ride_pace(speed_kph: float, target_kph: float):
    s = RideSession(target_km=5.0, use_gps=True)
    s.begin()
    s.set_pacemaker(target_kph)
    lat, lon = 55.75, 37.60
    for _ in range(60):
        lat += (speed_kph / 3.6) / M_PER_DEG_LAT
        s.tick(1.0, GpsFix(lat=lat, lon=lon, ele=100.0, speed_ms=speed_kph / 3.6))
    return s.state()

on_target = ride_pace(36.0, 36.0)  # 10 м/с против цели 10 м/с
assert on_target["pace_active"] and on_target["pace_target_kph"] == 36.0
assert abs(on_target["pace_gap_s"]) < 5, on_target
behind = ride_pace(36.0, 48.0)  # 10 м/с против цели 13.3 м/с
assert behind["pace_gap_s"] > 10, behind
print(f"pacing: ровно {on_target['pace_gap_s']:.1f} с, отстаём {behind['pace_gap_s']:.1f} с")

# 10) График мощности (PNG)
power_p = tmp / "power.png"
render_power_chart(ride, power_p)
assert power_p.stat().st_size > 1000, "график мощности"
print("power chart png: ok")

# 11) compat: open() внутри sitepackages.zip читается из архива
import builtins
import io
import mobile.compat  # noqa: F401  (ставит патч при импорте)
import zipfile

zipp = tmp / "sitepackages.zip"
with zipfile.ZipFile(zipp, "w") as zf:
    zf.writestr("branca/_cnames.json", '{"black": "#000000"}')
fake_path = str(zipp) + "/branca/_cnames.json"
with builtins.open(fake_path) as f:
    assert json.load(f)["black"] == "#000000", "zip-внутренний open() не сработал"
with builtins.open(fake_path, "rb") as f:
    assert f.read() == b'{"black": "#000000"}', "бинарный zip-open()"
normal_p = tmp / "plain.txt"
normal_p.write_text("hello", encoding="utf-8")
with builtins.open(normal_p, encoding="utf-8") as f:
    assert f.read() == "hello", "обычный open() сломан"
print("compat zip open: ok")

# 12) compat: matplotlib из zip — mpl-data распаковывается, import не падает
#     (на телефоне matplotlib_fname искал бы matplotlibrc внутри sitepackages.zip)
import matplotlib as mpl
import tempfile as _tempfile

zmm = tmp / "sim_android" / "sitepackages.zip"
zmm.parent.mkdir(parents=True, exist_ok=True)
with zipfile.ZipFile(zmm, "w") as zf:
    zf.writestr("matplotlib/mpl-data/matplotlibrc", "backend : Agg\n")
    zf.writestr(
        "matplotlib/mpl-data/stylelib/dark_background.mplstyle",
        "axes.facecolor : black\n",
    )
real_cache = tmp / "cache"
real_cache.mkdir()
old_tempdir, old_rc, old_cfg = _tempfile.tempdir, os.environ.get("MATPLOTLIBRC"), os.environ.get("MPLCONFIGDIR")
_orig_data_path = mpl.get_data_path
try:
    _tempfile.tempdir = str(real_cache)
    sys.path.insert(0, str(zmm))
    mobile.compat._prepare_matplotlib()
    rc_file = os.environ.get("MATPLOTLIBRC", "")
    assert rc_file.endswith("matplotlibrc"), rc_file
    assert os.path.isfile(rc_file), "MATPLOTLIBRC должен быть реальным файлом"
    assert os.environ.get("MPLCONFIGDIR", ""), "MPLCONFIGDIR не выставлен"
    extracted = real_cache / "matplotlib" / "mpl-data"
    assert (extracted / "stylelib" / "dark_background.mplstyle").is_file(), \
        "stylelib не распакован из zip"
    assert (extracted / "matplotlibrc").is_file(), "matplotlibrc не распакован"
    mobile.compat.fix_matplotlib()
    assert mpl.get_data_path() == str(extracted), "get_data_path не переключён"
    assert mpl.matplotlib_fname() == rc_file, "matplotlib_fname не видит MATPLOTLIBRC"
finally:
    _tempfile.tempdir = old_tempdir
    mpl.get_data_path = _orig_data_path
    if old_rc is None:
        os.environ.pop("MATPLOTLIBRC", None)
    else:
        os.environ["MATPLOTLIBRC"] = old_rc
    if old_cfg is None:
        os.environ.pop("MPLCONFIGDIR", None)
    else:
        os.environ["MPLCONFIGDIR"] = old_cfg
print("compat matplotlib from zip: ok")

# 13) compat: FontManager, созданный на Android пустым, наполняется шрифтами
#     in-place — text.py/backend_agg держат тот же singleton по имени, поэтому
#     подмены font_manager.fontManager недостаточно (баг «Failed to find font
#     DejaVu Sans ... fallback ... disabled» и пустые графики).
import shutil

from matplotlib import font_manager as _fmmod
import matplotlib.text as _mtext
import matplotlib.backends.backend_agg as _magg

_saved = {
    "singleton": _fmmod.fontManager,
    "text_ref": _mtext.fontManager,
    "agg_ref": getattr(_magg, "_fontManager", None),
    "mpl_extracted": mobile.compat._MPL_EXTRACTED,
    "font_extracted": mobile.compat._FONT_EXTRACTED,
    "registered": mobile.compat._FONTS_REGISTERED,
}
try:
    empty_fm = _fmmod.FontManager()
    empty_fm.ttflist = []
    empty_fm.afmlist = []
    _fmmod.fontManager = empty_fm
    _mtext.fontManager = empty_fm
    _magg._fontManager = empty_fm

    fonts_root = tmp / "real_mpl_data"
    shutil.copytree(
        Path(_fmmod.__file__).parent / "mpl-data" / "fonts", fonts_root / "fonts"
    )
    mobile.compat._MPL_EXTRACTED = str(fonts_root)
    mobile.compat._FONT_EXTRACTED = None
    mobile.compat._FONTS_REGISTERED = False
    mobile.compat.fix_matplotlib()

    assert mobile.compat._FONTS_REGISTERED, "шрифты не зарегистрированы в FontManager"
    assert len(_mtext.fontManager.ttflist) > 0, "text.py видит пустой FontManager"
    assert _fmmod.fontManager.findfont("DejaVu Sans"), "DejaVu Sans не найден"

    import matplotlib.pyplot as _plt

    _fig, _ax = _plt.subplots()
    _ax.set_xlabel("Дистанция, км", fontsize=9)
    _ax.set_ylabel("Скорость", fontweight="bold", fontsize=9.5)
    _out = tmp / "compat_font_chart.png"
    _fig.savefig(str(_out))
    _plt.close(_fig)
    assert _out.is_file() and _out.stat().st_size > 0, "график не отрендерился"
finally:
    _fmmod.fontManager = _saved["singleton"]
    _mtext.fontManager = _saved["text_ref"]
    if _saved["agg_ref"] is not None:
        _magg._fontManager = _saved["agg_ref"]
    mobile.compat._MPL_EXTRACTED = _saved["mpl_extracted"]
    mobile.compat._FONT_EXTRACTED = _saved["font_extracted"]
    mobile.compat._FONTS_REGISTERED = _saved["registered"]
print("compat font manager in-place: ok")

# 14) карта: объекты OSM (дома/зелень/вода) классифицируются и парсятся
from mobile import online_route as _orr

assert _orr.feature_kind({"building": "house"}) == "building"
assert _orr.feature_kind({"natural": "water"}) == "water"
assert _orr.feature_kind({"landuse": "forest"}) == "forest"
assert _orr.feature_kind({"leisure": "park"}) == "green"
assert _orr.feature_kind({"waterway": "river"}) == "water"
assert _orr.feature_kind({"highway": "primary"}) is None

_fake_overpass = {
    "elements": [
        {
            "type": "way",
            "tags": {"building": "yes"},
            "geometry": [
                {"lat": 55.0, "lon": 37.0},
                {"lat": 55.001, "lon": 37.0},
                {"lat": 55.001, "lon": 37.001},
                {"lat": 55.0, "lon": 37.0},
            ],
        },
        {
            "type": "way",
            "tags": {"waterway": "stream"},
            "geometry": [{"lat": 55.0, "lon": 37.0}, {"lat": 55.01, "lon": 37.01}],
        },
        {"type": "node", "tags": {"natural": "tree"}, "lat": 55.0, "lon": 37.0},
    ]
}
_saved_post = _orr._post
try:
    _orr._post = lambda *a, **k: _fake_overpass
    _feats = _orr.features_in_bounds(54.9, 55.1, 36.9, 37.1)
finally:
    _orr._post = _saved_post
_kinds = {f[0] for f in _feats}
assert _kinds == {"building", "water"}, _kinds
assert any(f[0] == "building" and f[2] for f in _feats), "дом должен быть полигоном"
assert any(f[0] == "water" and not f[2] for f in _feats), "ручей должен быть линией"
print("map objects OSM: ok")

# 15) карта: панорама и зум камеры (чистая математика, без окна)
import types as _types

from mobile.main import RidefolioApp as _RidefolioApp

_app = _RidefolioApp.__new__(_RidefolioApp)
_app.page = _types.SimpleNamespace(width=400.0, height=800.0)
_app._map_rendering = False
_app._map_dirty = False
_app._cam_bounds = (10.0, 10.01, 20.0, 20.01)  # span 0.01
_app._pan_dx = 100.0
_app._pan_dy = 50.0
_app._map_follow = True
_app._map_center = None
_app._map_span = None
_app._request_map_render = lambda: None
_app._apply_pan()
assert _app._map_follow is False
_c_lat, _c_lon = _app._map_center
assert abs(_c_lat - 10.005625) < 1e-9, _c_lat
assert abs(_c_lon - 20.0025) < 1e-9, _c_lon
assert abs(_app._map_span - 0.01) < 1e-12, _app._map_span
_app._set_zoom(0.002)
assert abs(_app._map_span - 0.002) < 1e-12, _app._map_span
_app._on_map_recenter(None)
assert _app._map_follow is True and _app._map_center is None
print("map camera pan/zoom: ok")

# 16) карта: сборка растровой подложки из тайлов (без сети — тайлы подменены)
from PIL import Image as _PILImage

from mobile import tiles as _tiles

_x, _y = _tiles._lonlat_to_px(55.75, 37.60, 12)
assert _x > 0 and _y > 0
assert _tiles._lonlat_to_px(55.76, 37.60, 12)[1] < _y, "южнее — пиксель больше"
_tz = _tiles._choose_zoom(55.74, 55.76, 37.58, 37.63, 400, 300)
assert 3 <= _tz <= 18

_saved_get_tile = _tiles._get_tile
try:
    _tiles._get_tile = lambda z, x, y, cache: _PILImage.new("RGB", (256, 256), (200, 210, 220))
    _img = _tiles.build_basemap(
        55.74, 55.76, 37.58, 37.63, 400, 300, tmp / "tiles"
    )
finally:
    _tiles._get_tile = _saved_get_tile
assert _img is not None and _img.size == (400, 300), _img
assert _tiles.build_basemap(55.76, 55.74, 37.58, 37.63, 400, 300, tmp) is None
print("map OSM tiles: ok")

print("MOBILE SMOKE PASS")
