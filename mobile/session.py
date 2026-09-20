"""Ride session: thin controller around the RideEngine.

Keeps the old public API (begin/tick/state/build_ride) so existing callers
and tests keep working, but all math now runs in the incremental engine.
Adds Ghost Mode (race a past ride) and Pacemaker (hold a target speed).
"""
from __future__ import annotations

import bisect
from datetime import datetime, timedelta
from typing import List, Optional, Sequence, Tuple

from app.core.analytics import haversine_m
from app.core.ride import Ride, RidePoint
from app.core.simulator import RideSimulator

from mobile.engine import RideEngine

_GHOST_MIN_SPAN_M = 5.0   # ignore ghost gaps shorter than this
_PACE_MIN_KPH = 5.0
_PACE_MAX_KPH = 80.0

_ROUTE_GRADE_SPAN_M = 25.0
_ROUTE_BASE_KPH = 26.0


class RouteFollower:
    """Идёт по загруженному GPX-маршруту без GPS (встроенный навигатор).

    Координаты/высота берутся из полилинии маршрута интерполяцией по
    пройденной дистанции, скорость — простая модель с учётом уклона.
    """

    def __init__(self, points: Sequence[RidePoint]) -> None:
        self.lats: List[float] = []
        self.lons: List[float] = []
        self.eles: List[float] = []
        self.cum: List[float] = []
        total = 0.0
        prev = None
        for p in points:
            if p.lat is None or p.lon is None:
                continue
            if prev is not None:
                total += haversine_m(prev[0], prev[1], p.lat, p.lon)
            self.lats.append(float(p.lat))
            self.lons.append(float(p.lon))
            self.eles.append(float(p.ele) if p.ele is not None else 0.0)
            self.cum.append(total)
            prev = (p.lat, p.lon)

    @property
    def valid(self) -> bool:
        return len(self.cum) >= 2

    @property
    def length_m(self) -> float:
        return self.cum[-1] if self.cum else 0.0

    def _idx_at(self, dist_m: float) -> int:
        return max(0, min(len(self.cum) - 1, bisect.bisect_left(self.cum, dist_m)))

    def sample(self, dist_m: float) -> Tuple[float, float, float]:
        d = max(0.0, min(self.length_m, dist_m))
        i = self._idx_at(d)
        if i <= 0:
            return self.lats[0], self.lons[0], self.eles[0]
        d0, d1 = self.cum[i - 1], self.cum[i]
        if d1 - d0 < 1e-6:
            return self.lats[i], self.lons[i], self.eles[i]
        f = (d - d0) / (d1 - d0)
        return (
            self.lats[i - 1] + f * (self.lats[i] - self.lats[i - 1]),
            self.lons[i - 1] + f * (self.lons[i] - self.lons[i - 1]),
            self.eles[i - 1] + f * (self.eles[i] - self.eles[i - 1]),
        )

    def grade_at(self, dist_m: float) -> float:
        """Средний уклон, % (окно ±25 м)."""
        d0 = max(0.0, dist_m - _ROUTE_GRADE_SPAN_M)
        d1 = min(self.length_m, dist_m + _ROUTE_GRADE_SPAN_M)
        if d1 - d0 < 5.0:
            return 0.0
        _, _, e0 = self.sample(d0)
        _, _, e1 = self.sample(d1)
        return (e1 - e0) / (d1 - d0) * 100.0


class GpsFix:
    __slots__ = ("lat", "lon", "ele", "speed_ms", "ts", "accuracy_m", "heading")

    def __init__(
        self,
        lat: float | None = None,
        lon: float | None = None,
        ele: float | None = None,
        speed_ms: float | None = None,
        ts=None,
        accuracy_m: float | None = None,
        heading: float | None = None,
    ) -> None:
        self.lat = lat
        self.lon = lon
        self.ele = ele
        self.speed_ms = speed_ms
        self.ts = ts
        self.accuracy_m = accuracy_m
        self.heading = heading


class RideSession:
    def __init__(self, target_km: float = 50.0, use_gps: bool = False) -> None:
        self.target_km = target_km
        self.use_gps = use_gps
        self.engine = RideEngine(target_m=target_km * 1000.0)
        self.sim = RideSimulator(target_km=target_km)
        self.finished = False
        self.started = False
        self.paused = False
        self.last_fix_ok = True
        self._sim_time_s = 0.0
        self._sim_started_at: Optional[datetime] = None
        self.ghosts: List[dict] = []
        self.record_km_targets: List[float] = []
        self.pace_target_kph: Optional[float] = None
        self.route: Optional[RouteFollower] = None
        self._route_dist_m = 0.0
        self._route_speed_ms = _ROUTE_BASE_KPH / 3.6

    def set_target(self, target_km: float) -> None:
        self.target_km = max(0.1, target_km)
        self.engine.target_m = self.target_km * 1000.0
        self.sim = RideSimulator(target_km=self.target_km)

    def set_mass(self, rider_kg: Optional[float] = None, bike_kg: Optional[float] = None) -> None:
        self.engine.set_mass(rider_kg=rider_kg, bike_kg=bike_kg)

    def set_record_distance(self, target_km: float) -> None:
        """Свой рекорд: лучший отрезок заданной длины (запоминается на заезд)."""
        if target_km not in self.record_km_targets:
            self.record_km_targets.append(target_km)
        self.engine.set_record_distance(target_km * 1000.0)

    # ------------------------------------------------------ route (navigator)

    def set_route(self, points: Sequence[RidePoint]) -> float:
        """Загрузить маршрут для езды по нему без GPS. Возвращает длину, м."""
        follower = RouteFollower(points)
        self.route = follower if follower.valid else None
        self._route_dist_m = 0.0
        self._route_speed_ms = _ROUTE_BASE_KPH / 3.6
        return self.route.length_m if self.route else 0.0

    def clear_route(self) -> None:
        self.route = None
        self._route_dist_m = 0.0

    @property
    def route_left_m(self) -> float:
        if self.route is None:
            return 0.0
        return max(0.0, self.route.length_m - self._route_dist_m)

    @property
    def route_progress(self) -> float:
        if self.route is None or self.route.length_m <= 0.0:
            return 0.0
        return min(1.0, self._route_dist_m / self.route.length_m)

    # ---------------------------------------------------------- ghost mode

    def _make_ghost(self, points: Sequence[RidePoint], name: Optional[str] = None) -> Optional[dict]:
        """Build a race profile from a past ride (DB or GPX)."""
        dists: List[float] = []
        times: List[float] = []
        prev_d = None
        for p in points:
            if p.dist is None or p.sec is None:
                continue
            if prev_d is not None and p.dist - prev_d < _GHOST_MIN_SPAN_M:
                continue
            dists.append(p.dist)
            times.append(float(p.sec))
            prev_d = p.dist
        if len(dists) < 2:
            return None
        return {
            "name": name or "Призрак",
            "dists": dists,
            "times": times,
            "total_s": times[-1],
            "offset_dist_m": 0.0,
            "offset_time_s": 0.0,
            "start_user_time_s": 0.0,
            "started": False,
        }

    def set_ghost(self, points: Sequence[RidePoint], name: Optional[str] = None) -> bool:
        """Load ONE past ride to race against (replaces the current list)."""
        g = self._make_ghost(points, name)
        self.ghosts = [g] if g else []
        return g is not None

    def add_ghost(self, points: Sequence[RidePoint], name: Optional[str] = None) -> bool:
        """Add another rival to the race (multi-ghost mode)."""
        g = self._make_ghost(points, name)
        if g is None:
            return False
        self.ghosts.append(g)
        return True

    def clear_ghost(self) -> None:
        self.ghosts = []

    @property
    def ghost(self) -> Optional[dict]:
        """Legacy accessor: first rival."""
        return self.ghosts[0] if self.ghosts else None

    def start_ghost_now(self) -> bool:
        """Start the race RIGHT HERE, mid-ride or from the beginning.

        Starts every rival whose profile still reaches the current distance.
        Returns True if at least one ghost started.
        """
        dist = self.engine.distance_m
        started = False
        for g in self.ghosts:
            if dist >= g["dists"][-1] - _GHOST_MIN_SPAN_M:
                continue  # призрак уже позади — его профиль кончился
            g_t = self._ghost_elapsed_at(g, dist)
            if g_t is None:
                continue
            g["offset_dist_m"] = dist
            g["offset_time_s"] = g_t
            g["start_user_time_s"] = self.engine.elapsed_s
            g["started"] = True
            started = True
        return started

    def stop_ghost(self) -> None:
        for g in self.ghosts:
            g["started"] = False

    def _ghost_elapsed_at(self, g: dict, dist_m: float) -> Optional[float]:
        """Ghost's elapsed time at a given distance (linear interpolation)."""
        if g is None:
            return None
        if dist_m <= g["dists"][0]:
            return g["times"][0]
        i = bisect.bisect_left(g["dists"], dist_m)
        if i >= len(g["dists"]):
            return g["times"][-1]
        if i == 0:
            return None
        d0, d1 = g["dists"][i - 1], g["dists"][i]
        if d1 - d0 < _GHOST_MIN_SPAN_M:
            return None
        frac = (dist_m - d0) / (d1 - d0)
        return g["times"][i - 1] + frac * (g["times"][i] - g["times"][i - 1])

    @staticmethod
    def _ghost_dist_at_time(g: dict, t: float) -> Optional[float]:
        """Inverse ghost profile: distance covered at ghost elapsed time."""
        if g is None or t <= g["times"][0]:
            return g["dists"][0]
        i = bisect.bisect_left(g["times"], t)
        if i >= len(g["times"]):
            return g["dists"][-1]
        if i == 0:
            return g["dists"][0]
        t0, t1 = g["times"][i - 1], g["times"][i]
        if t1 - t0 < 0.1:
            return g["dists"][i]
        frac = (t - t0) / (t1 - t0)
        return g["dists"][i - 1] + frac * (g["dists"][i] - g["dists"][i - 1])

    def race_state(self) -> dict:
        """Time & distance deltas vs every active ghost for the CURRENT second.

        All metrics are race-relative: each ghost started at the point where
        the user pressed «Запустить призрака».

        Returns:
          ghost_race: True while at least one race is active.
          time_delta_s / distance_delta_m: deltas vs the strongest rival
              (the one the user is furthest behind). <0 = user AHEAD.
          ghosts: per-rival deltas [{name, time_delta_s, distance_delta_m}].
        """
        if not self.ghosts:
            return {"ghost_race": False}
        dist = self.engine.distance_m
        elapsed = self.engine.elapsed_s
        rivals = []
        for g in self.ghosts:
            if not g["started"]:
                continue
            user_race_time = max(0.0, elapsed - g["start_user_time_s"])
            ghost_now_t = self._ghost_elapsed_at(g, dist)
            if ghost_now_t is None:
                continue
            ghost_race_time = max(0.0, ghost_now_t - g["offset_time_s"])
            time_delta = user_race_time - ghost_race_time
            ghost_dist_now = self._ghost_dist_at_time(
                g, g["offset_time_s"] + user_race_time
            )
            rivals.append(
                {
                    "name": g["name"],
                    "time_delta_s": time_delta,
                    "distance_delta_m": dist - ghost_dist_now,
                    "race_time_s": user_race_time,
                }
            )
        if not rivals:
            return {"ghost_race": False}
        primary = max(rivals, key=lambda r: r["time_delta_s"])
        return {
            "ghost_race": True,
            "time_delta_s": primary["time_delta_s"],
            "distance_delta_m": primary["distance_delta_m"],
            "race_time_s": primary["race_time_s"],
            "primary_name": primary["name"],
            "ghosts": rivals,
        }

    def race_phrase(self) -> Optional[str]:
        """A ready-to-speak sentence for the audio navigator."""
        st = self.race_state()
        if not st["ghost_race"]:
            return None
        t = st["time_delta_s"]
        d = st["distance_delta_m"]
        if abs(t) < 2.0 and abs(d) < 15.0:
            return "Уровень с призраком!" if t <= 0 else "Призрак пока ровно с тобой"
        if t <= 0:
            return f"Отличный темп, ты впереди на {abs(t):.0f} секунд"
        return (
            f"Отставание {t:.0f} секунд, до призрака "
            f"{max(0.0, -d):.0f} метров"
        )

    def status_phrase(self) -> Optional[str]:
        """Ready-to-speak line: race first, else pacemaker schedule."""
        p = self.race_phrase()
        if p is not None:
            return p
        if self.pace_target_kph and self.engine.distance_m > 10.0:
            gap = (
                self.engine.elapsed_s
                - self.engine.distance_m / (self.pace_target_kph / 3.6)
            )
            if gap <= 0:
                return f"Отличный темп, впереди графика на {abs(gap):.0f} секунд"
            return f"Отставание от графика {gap:.0f} секунд"
        return None

    # ---------------------------------------------------------- pacemaker

    def set_pacemaker(self, speed_kph: Optional[float]) -> None:
        if speed_kph is None:
            self.pace_target_kph = None
        else:
            self.pace_target_kph = max(_PACE_MIN_KPH, min(_PACE_MAX_KPH, speed_kph))

    # --------------------------------------------------------- ride flow

    def begin(self) -> None:
        self.engine.reset()
        self.engine.target_m = self.target_km * 1000.0
        for km in self.record_km_targets:
            self.engine.set_record_distance(km * 1000.0)
        self.sim = RideSimulator(target_km=self.target_km)
        self.finished = False
        self.started = True
        self.paused = False
        self.last_fix_ok = True
        self._sim_time_s = 0.0
        self._route_dist_m = 0.0
        self._route_speed_ms = _ROUTE_BASE_KPH / 3.6
        self._sim_started_at = datetime.now()

    def stop(self) -> None:
        self.started = False

    def add_fix(self, fix: GpsFix) -> None:
        """Feed one GPS fix (stream callback)."""
        if not self.started or self.paused:
            return
        if fix.lat is not None and fix.lon is not None:
            self.last_fix_ok = True
            self.engine.add_fix(
                lat=fix.lat,
                lon=fix.lon,
                ele=fix.ele,
                ts=fix.ts,
                speed_ms=fix.speed_ms,
                accuracy_m=fix.accuracy_m,
            )
            self.finished = self.engine.finished
        else:
            self.last_fix_ok = False

    def tick(self, dt: float, fix: Optional[GpsFix] = None) -> None:
        """Legacy 1 Hz polling path: either a GPS fix or simulator step."""
        if not self.started or self.paused:
            return
        if self.use_gps:
            if fix is not None and fix.lat is not None:
                self.last_fix_ok = True
                self.engine.add_fix(
                    lat=fix.lat,
                    lon=fix.lon,
                    ele=fix.ele,
                    ts=fix.ts,
                    speed_ms=fix.speed_ms,
                    accuracy_m=fix.accuracy_m,
                )
            else:
                self.last_fix_ok = False
        elif self.route is not None and self.route.valid:
            # Встроенный навигатор: едем по загруженному маршруту без GPS
            self._sim_time_s += dt
            grade = self.route.grade_at(self._route_dist_m)
            target_kph = _ROUTE_BASE_KPH
            if grade > 0.5:
                target_kph -= min(16.0, grade * 4.5)
            elif grade < -0.5:
                target_kph += min(14.0, -grade * 3.0)
            target_ms = max(8.0, min(45.0, target_kph)) / 3.6
            self._route_speed_ms += (target_ms - self._route_speed_ms) * min(1.0, dt / 3.0)
            speed_ms = min(45.0 / 3.6, max(8.0 / 3.6, self._route_speed_ms))
            self._route_speed_ms = speed_ms
            self._route_dist_m = min(
                self.route.length_m, self._route_dist_m + speed_ms * dt
            )
            lat, lon, ele = self.route.sample(self._route_dist_m)
            self.engine.add_fix(
                lat=lat,
                lon=lon,
                ele=ele,
                ts=self._sim_started_at + timedelta(seconds=self._sim_time_s),
                speed_ms=speed_ms,
                accuracy_m=0.0,
            )
        else:
            st = self.sim.step(dt)
            self._sim_time_s += dt
            lat, lon = self.sim.project(st.distance_m)
            self.engine.add_fix(
                lat=lat,
                lon=lon,
                ele=st.elevation_m,
                ts=self._sim_started_at + timedelta(seconds=self._sim_time_s),
                speed_ms=st.speed_kph / 3.6,
                accuracy_m=0.0,
            )
        self.finished = self.engine.finished
        if (
            not self.finished
            and not self.use_gps
            and self.route is not None
            and self.route.length_m > 100.0
            and self._route_dist_m >= self.route.length_m - 0.5
        ):
            # доехали до конца маршрута — завершаем, даже если GPS-дистанция
            # чуть короче из-за сглаживания координат
            self.finished = True

    # --------------------------------------------------------------- state

    def compare_state(self) -> dict:
        """Time-gap vs ghost and vs pacemaker target, current distance."""
        dist_m = self.engine.distance_m
        elapsed = self.engine.elapsed_s
        out: dict = {
            "ghost_active": bool(self.ghosts),
            "ghost_count": len(self.ghosts),
            "ghost_racing": any(g["started"] for g in self.ghosts),
            "ghost_total_s": self.ghosts[0]["total_s"] if self.ghosts else 0.0,
            "ghost_gap_s": None,
            "ghost_time_delta_s": None,
            "ghost_distance_delta_m": None,
            "ghost_list": [],
            "pace_active": self.pace_target_kph is not None,
            "pace_target_kph": self.pace_target_kph or 0.0,
            "pace_gap_s": None,
        }
        if self.ghosts:
            race = self.race_state()
            if race["ghost_race"]:
                # ghost_gap_s kept as alias: <0 = user ahead (matches old UI)
                out["ghost_gap_s"] = race["time_delta_s"]
                out["ghost_time_delta_s"] = race["time_delta_s"]
                out["ghost_distance_delta_m"] = race["distance_delta_m"]
                out["ghost_list"] = race["ghosts"]
            elif out["ghost_racing"]:
                out["ghost_gap_s"] = None  # race just finished its profile
            else:
                g_t = self._ghost_elapsed_at(self.ghosts[0], dist_m)
                if g_t is not None:
                    out["ghost_gap_s"] = elapsed - g_t  # >0 = behind the ghost
        if self.pace_target_kph and dist_m > 10.0:
            expected_s = dist_m / (self.pace_target_kph / 3.6)
            out["pace_gap_s"] = elapsed - expected_s  # >0 = behind target
        return out

    def state(self) -> dict:
        st = self.engine.snapshot()
        st.update(self.compare_state())
        st["finished"] = self.finished
        st["route_active"] = self.route is not None
        st["route_length_m"] = self.route.length_m if self.route else 0.0
        st["route_left_m"] = self.route_left_m
        st["route_progress"] = self.route_progress
        return st

    @property
    def points(self):
        return self.engine.points

    def build_ride(self) -> Ride:
        self.engine.finalize_climbs()
        return Ride(
            name=f"Тренировка {datetime.now():%d.%m.%Y %H:%M}",
            source="mobile",
            started_at=self.engine.start_ts or datetime.now(),
            points=self.engine.points,
        )

    def build_report(self) -> dict:
        return self.engine.build_report()
