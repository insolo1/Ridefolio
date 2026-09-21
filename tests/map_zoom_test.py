"""Проверка «приближения к моему местоположению» на карте навигатора.

Камера, следующая за «Я», вынесена в чистую функцию
``mobile.main.follow_camera`` — здесь проверяется именно то, что при
известной позиции кадр прижимается к текущей точке, а не показывает
весь маршрут целиком.

Запуск: python tests\map_zoom_test.py
"""
from __future__ import annotations

import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from mobile.main import follow_camera  # noqa: E402

# Москва (ориентир) — скорость у констант велосипедная
LAT, LON = 55.75, 37.617
COS = math.cos(math.radians(LAT + 0.0125))
NAV_PX = (760, 1000)          # полноэкранный навигатор
M_PER_DEG = 111320.0


def in_frame(me_lat, me_lon, lat0, lat1, lon0, lon1) -> bool:
    return lat0 <= me_lat <= lat1 and lon0 <= me_lon <= lon1


def rel_y(me_lat, lat0, lat1) -> float:
    return (me_lat - lat0) / (lat1 - lat0)


# Маршрут ≈ 2,5 км к северу: lat 55.750 → 55.7725 (0,0225°)
route = [(LAT + i * 0.0002, LON) for i in range(120)]
ride_pts = [(LAT, LON), (LAT + 0.0001, LON)]

# 1) Навигатор открыт, поездка ещё не начата, есть живой GPS-фикс.
#    Камера должна прижаться к точке «Я» (крупный план), а не
#    показывать весь 2,5-километровый маршрут.
me = (LAT, LON)
lat0, lat1, lon0, lon1 = follow_camera(
    *me, COS, NAV_PX,
    live_speed_ms=0.0, ride_coords=[],
    route_coords=route, me_heading=None,
)
span = (lat1 - lat0) * M_PER_DEG
assert span < 1400.0, f"кадр слишком широкий: {span:.0f} м"
assert in_frame(*me, lat0, lat1, lon0, lon1), "«Я» не попало в кадр"
assert LAT + 0.0225 > lat1, "весь маршрут не должен влезать в крупный план"
print(f"zoom на фикс: кадр {span:.0f} м, «Я» в кадре, маршрут за кадром OK")

# 2) Стоим на месте, маршрут впереди (на север): взгляд вперёд по
#    маршруту, «Я» чуть ниже центра кадра.
lat0, lat1, lon0, lon1 = follow_camera(
    *me, COS, NAV_PX,
    live_speed_ms=0.0, ride_coords=ride_pts,
    route_coords=route, me_heading=None,
)
assert in_frame(*me, lat0, lat1, lon0, lon1), "«Я» вне кадра при остановке"
assert rel_y(LAT, lat0, lat1) < 0.5, "при взгляде на север «Я» должно быть ниже центра"
print(f"стоп, смотрим вперёд: rel_y={rel_y(LAT, lat0, lat1):.2f} OK")

# 3) Курс из GPS (heading=90°, едем на восток): камера поворачивается
#    по курсу, «Я» остаётся в кадре.
lat0, lat1, lon0, lon1 = follow_camera(
    *me, COS, NAV_PX,
    live_speed_ms=2.0, ride_coords=ride_pts,
    route_coords=route, me_heading=90.0,
)
assert in_frame(*me, lat0, lat1, lon0, lon1), "курс 90° выкинул «Я» из кадра"
print("курс из GPS (heading=90°): «Я» в кадре OK")

# 4) Скорость расширяет коридор, но это по-прежнему крупный план.
slow0, slow1, _, _ = follow_camera(
    *me, COS, NAV_PX,
    live_speed_ms=2.0, ride_coords=ride_pts, route_coords=route,
)
fast0, fast1, _, _ = follow_camera(
    *me, COS, NAV_PX,
    live_speed_ms=60.0 / 3.6, ride_coords=ride_pts, route_coords=route,
)
slow_span = (slow1 - slow0) * M_PER_DEG
fast_span = (fast1 - fast0) * M_PER_DEG
assert fast_span > slow_span + 200.0, "на скорости кадр должен быть шире"
assert fast_span < 6000.0, "это всё ещё крупный план, не обзор маршрута"
print(f"скорость расширяет кадр: {slow_span:.0f} м - {fast_span:.0f} м OK")

# 5) Камера цепляется за позицию «Я» даже когда есть трек/маршрут.
lat0, lat1, lon0, lon1 = follow_camera(
    *me, COS, NAV_PX,
    live_speed_ms=4.0, ride_coords=ride_pts, route_coords=route,
)
assert in_frame(LAT, LON, lat0, lat1, lon0, lon1), "камера не удержала «Я»"
print("кадр содержит позицию «Я»: OK")

print("\nMAP ZOOM PASS")