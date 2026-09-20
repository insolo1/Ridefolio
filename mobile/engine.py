"""Incremental ride engine: pure math, no UI/Flutter dependencies.

Every algorithm updates O(1)..O(log n) state per incoming GPS fix, so the
heavy lifting never blocks the UI thread. A full report is only assembled
once, after the ride ends.
"""
from __future__ import annotations

import bisect
import math
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Deque, List, Optional

from app.core.analytics import haversine_m
from app.core.ride import RidePoint

from typing import Sequence as _Sequence

# ---- tuning constants (GPS noise, thresholds) -----------------------------

MAX_ACCURACY_M = 30.0          # fixes worse than this are dropped
MIN_MOVE_STEP_M = 1.2          # duplicates / jitter closer than this add no distance
MOVING_SPEED_KPH = 2.0         # below this the rider is considered stopped

SPEED_EMA_ALPHA = 0.35         # speed smoothing (higher = more reactive)
ALT_EMA_ALPHA = 0.25           # altitude smoothing (rejects GPS vertical noise)
ELEV_MIN_DELTA_M = 0.5         # positive altitude step smaller than this is noise

CLIMB_GAIN_MIN_M = 20.0        # a "climb" must gain at least this much
CLIMB_MIN_LENGTH_M = 150.0     # ... over at least this horizontal distance
CLIMB_LOOKBACK_S = 10.0        # window for the opening "sustained rise" check
CLIMB_START_RISE_M = 1.0       # smoothed rise inside the window that opens a climb
CLIMB_CLOSE_DROP_M = 3.0       # drop from the peak (hysteresis) that closes it

COAST_LOOKBACK_S = 8.0         # window used to detect deceleration
COAST_SPEED_DROP = 0.93        # speed fell below 93% of the lookback value
COAST_MIN_SPEED_KPH = 3.0      # no coasting below this speed
COAST_MAX_DOWNHILL_GRADE = -0.5  # %: coasting counts only flat/uphill terrain

FASTEST_KM_M = 1000.0
FASTEST_WINDOW_M = 12000.0     # sliding window kept for fastest 1/5/10 km search
RECORD_TARGETS_M = (1000, 5000, 10000)

SS_REF_SPEED_KPH = 35.0        # speed considered "threshold" for suffer score

# ---- estimated power (Watts) -----------------------------------------------
# Physics-based estimate without a power meter:
#   P = rolling + aero drag + slope + acceleration
RIDER_MASS_KG = 77.0           # default rider weight (editable in settings)
BIKE_MASS_KG = 13.0            # default bike weight (editable in settings)
ROLL_COEFF = 0.004             # Crr, road tyres on asphalt
AERO_CD = 0.9                  # drag coefficient, road bike + hoods
AERO_AREA_M2 = 0.45            # frontal area, road position
AIR_DENSITY_KG_M3 = 1.225
GRAVITY_M_S2 = 9.81
POWER_MIN_V_M_S = 0.5          # below this speed power = 0
POWER_GRADE_SPAN_M = 20.0      # altitude span used to estimate the grade
NP_WINDOW_S = 30.0             # NP 30-second smoothing window
HUMAN_EFFICIENCY = 0.23        # mechanical work / metabolic energy


def _kcal(energy_j: float) -> float:
    """kJ механической работы → ккал метаболической энергии."""
    if energy_j <= 0.0:
        return 0.0
    return energy_j / 4184.0 / HUMAN_EFFICIENCY


SPEED_ZONES = (
    (10.0, "<10"),
    (15.0, "10-15"),
    (20.0, "15-20"),
    (25.0, "20-25"),
    (30.0, "25-30"),
    (40.0, "30-40"),
    (math.inf, "40+"),
)


def _zone_name(kph: float) -> str:
    for top, name in SPEED_ZONES:
        if kph < top:
            return name
    return "40+"


def climb_category(avg_gradient_pct: float, length_m: float) -> Optional[str]:
    """UCI-style climb category from average gradient and length."""
    km = length_m / 1000.0
    g = avg_gradient_pct
    if g >= 6.5 and km >= 1.5:
        return "HC"
    if g >= 5.0 and km >= 1.5:
        return "Cat 1"
    if g >= 4.0 and km >= 2.0:
        return "Cat 2"
    if g >= 3.0 and km >= 3.0:
        return "Cat 3"
    if km >= 1.0 and g >= 2.0:
        return "Cat 4"
    return None


@dataclass
class Climb:
    dist_start_m: float
    dist_end_m: float
    gain_m: float
    length_m: float
    avg_gradient_pct: float
    category: str

    @property
    def length_km(self) -> float:
        return self.length_m / 1000.0

    def as_dict(self) -> dict:
        return {
            "dist_start_m": round(self.dist_start_m, 1),
            "dist_end_m": round(self.dist_end_m, 1),
            "gain_m": round(self.gain_m, 1),
            "length_m": round(self.length_m, 1),
            "avg_gradient_pct": round(self.avg_gradient_pct, 2),
            "category": self.category,
        }


class RideEngine:
    """Collects GPS fixes and maintains every live statistic incrementally."""

    def __init__(self, target_m: float = 0.0) -> None:
        self.target_m = max(0.0, target_m)
        self.rider_mass_kg = RIDER_MASS_KG
        self.bike_mass_kg = BIKE_MASS_KG
        self.collect_power_history = False
        self.reset()

    def set_mass(self, rider_kg: Optional[float] = None, bike_kg: Optional[float] = None) -> None:
        if rider_kg is not None and rider_kg > 0:
            self.rider_mass_kg = float(rider_kg)
        if bike_kg is not None and bike_kg > 0:
            self.bike_mass_kg = float(bike_kg)

    # ------------------------------------------------------------------ state

    def reset(self) -> None:
        self.points: List[RidePoint] = []
        self.start_ts: Optional[datetime] = None
        self.finished = False

        self.distance_m = 0.0
        self.elapsed_s = 0.0
        self.moving_s = 0.0
        self.stopped_s = 0.0

        self._speed_ema = 0.0
        self.max_speed_kph = 0.0
        self._alt_ema: Optional[float] = None
        self.start_alt: Optional[float] = None
        self.elev_gain_m = 0.0
        self.elev_loss_m = 0.0

        self.zones: dict = {name: 0.0 for _, name in SPEED_ZONES}
        self.fastest_km_speed_kph = 0.0
        self.fastest_km_time_s = 0.0
        self.record_targets: List[float] = list(RECORD_TARGETS_M)
        self.records: dict = {
            m: {
                "speed_kph": 0.0, "time_s": 0.0,
                "start_m": 0.0, "end_m": 0.0,
                "start_sec": 0.0, "end_sec": 0.0,
            }
            for m in RECORD_TARGETS_M
        }
        self.coasting_s = 0.0
        self.climbs: List[Climb] = []

        self.power_w = 0.0
        self.power_30s_w = 0.0
        self.max_power_w = 0.0
        self.np_w = 0.0
        self._np_acc = 0.0
        self._np_dt = 0.0
        self._pow_ring: Deque[tuple] = deque()
        self._power_sum = 0.0
        self._power_n = 0
        self.power_history: List[float] = []
        self.energy_j = 0.0

        self._cum_dist: List[float] = [0.0]
        self._cum_time: List[float] = [0.0]
        self._coast_ring: Deque[tuple] = deque()
        self._alt_ring: Deque[tuple] = deque()
        self._grade_ring: Deque[tuple] = deque()
        self._climb: Optional[dict] = None
        self._last_ts: Optional[datetime] = None
        self._last_lat: Optional[float] = None
        self._last_lon: Optional[float] = None
        self._prev_speed_ms: Optional[float] = None
        self._prev_speed_ts: Optional[datetime] = None

    # ------------------------------------------------------------------ input

    def add_fix(
        self,
        lat: float,
        lon: float,
        ele: Optional[float] = None,
        ts: Optional[datetime] = None,
        speed_ms: Optional[float] = None,
        accuracy_m: Optional[float] = None,
    ) -> bool:
        """Feed one GPS fix. Returns True if the fix was accepted."""
        if accuracy_m is not None and accuracy_m > MAX_ACCURACY_M:
            return False
        if ele is None:
            ele = self._alt_ema or 0.0
        if ts is None:
            # no real timestamp (polling fallback): keep the clock monotonic
            now = (
                self._last_ts + timedelta(seconds=1.0)
                if self._last_ts is not None
                else datetime.now()
            )
        else:
            now = ts

        if self.start_ts is None:
            self.start_ts = now
            self._alt_ema = float(ele)
            self.start_alt = float(ele)
            self._last_ts = now
            self._last_lat, self._last_lon = lat, lon
            self.points.append(self._mk_point(now, lat, lon, ele, 0.0, 0.0))
            if self.collect_power_history:
                self.power_history.append(0.0)
            return True

        dt = (now - self._last_ts).total_seconds()
        if dt <= 0:
            return False
        d = haversine_m(self._last_lat, self._last_lon, lat, lon)
        if d > 0.0:
            self._last_lat, self._last_lon = lat, lon

        # --- speed (prefer the GPS speedometer, fall back to d/dt) --------
        if speed_ms and speed_ms > 0.0:
            raw_kph = speed_ms * 3.6
        elif dt > 0.01:
            raw_kph = (d / dt) * 3.6
        else:
            raw_kph = 0.0
        self._speed_ema += SPEED_EMA_ALPHA * (raw_kph - self._speed_ema)
        if self._speed_ema > self.max_speed_kph:
            self.max_speed_kph = self._speed_ema

        # --- time accounting ----------------------------------------------
        self.elapsed_s += dt
        if self._speed_ema > MOVING_SPEED_KPH:
            self.moving_s += dt
        else:
            self.stopped_s += dt

        # --- elevation (smoothed; small deltas are GPS noise) --------------
        if self._alt_ema is not None:
            prev_alt = self._alt_ema
            self._alt_ema += ALT_EMA_ALPHA * (float(ele) - self._alt_ema)
            delta = self._alt_ema - prev_alt
            if delta > ELEV_MIN_DELTA_M:
                self.elev_gain_m += delta
            elif delta < -ELEV_MIN_DELTA_M:
                self.elev_loss_m += -delta
            self._update_climbs(delta, d)
        else:
            self._alt_ema = float(ele)

        # --- distance ------------------------------------------------------
        if d >= MIN_MOVE_STEP_M:
            self.distance_m += d
            self._grade_ring.append((self.distance_m, self._alt_ema))
            while (
                self._grade_ring
                and self.distance_m - self._grade_ring[0][0] > POWER_GRADE_SPAN_M
            ):
                self._grade_ring.popleft()
            self._update_records(d, dt)
            self._update_coasting(dt)
        self._last_ts = now
        self._update_power(dt)

        # --- speed zones ----------------------------------------------------
        self.zones[_zone_name(self._speed_ema)] += dt

        # --- sample point ---------------------------------------------------
        self.points.append(
            self._mk_point(now, lat, lon, ele, self._speed_ema, self.distance_m)
        )
        if self.target_m > 0.0 and self.distance_m >= self.target_m:
            self.finished = True
        return True

    def _mk_point(self, ts, lat, lon, ele, speed, dist) -> RidePoint:
        return RidePoint(
            sec=(ts - self.start_ts).total_seconds(),
            lat=lat,
            lon=lon,
            ele=ele,
            speed=speed,
            dist=dist,
            ts=ts,
        )

    # ---------------------------------------------------- fastest 1/5/10 km

    def set_record_distance(self, target_m: float) -> float:
        """Добавить свой рекорд: лучший отрезок заданной длины (м)."""
        target_m = float(max(50.0, min(200000.0, target_m)))
        if target_m == int(target_m):
            target_m = int(target_m)  # целые метры — целый ключ (JSON-совместимо)
        if target_m not in self.records:
            self.record_targets.append(target_m)
            self.records[target_m] = {
                "speed_kph": 0.0, "time_s": 0.0,
                "start_m": 0.0, "end_m": 0.0,
                "start_sec": 0.0, "end_sec": 0.0,
            }
        return target_m

    def _update_records(self, d: float, dt: float) -> None:
        """Maintains the fastest-time sliding-window record for every target."""
        cd, ct = self._cum_dist, self._cum_time
        cd.append(cd[-1] + d)
        ct.append(ct[-1] + dt)
        # окно должно вмещать самый длинный рекорд
        window_m = max(FASTEST_WINDOW_M, max(self.record_targets) + 200.0)
        while cd[-1] - cd[0] > window_m:
            cd.pop(0)
            ct.pop(0)
        for target in self.record_targets:
            rec = self.records[target]
            target_d = cd[-1] - target
            if target_d < cd[0]:
                continue
            i = bisect.bisect_left(cd, target_d)
            if i <= 0 or i >= len(cd) or cd[i] == cd[i - 1]:
                continue
            frac = (target_d - cd[i - 1]) / (cd[i] - cd[i - 1])
            t_at = ct[i - 1] + frac * (ct[i] - ct[i - 1])
            seg_time = ct[-1] - t_at
            if seg_time > 0.0:
                seg_speed = 3.6 * target / seg_time
                if seg_speed > rec["speed_kph"]:
                    rec["speed_kph"] = seg_speed
                    rec["time_s"] = seg_time
                    rec["start_m"] = target_d
                    rec["end_m"] = cd[-1]
                    rec["start_sec"] = t_at
                    rec["end_sec"] = ct[-1]
        # backward-compatible fastest-km shortcuts
        self.fastest_km_speed_kph = self.records[FASTEST_KM_M]["speed_kph"]
        self.fastest_km_time_s = self.records[FASTEST_KM_M]["time_s"]

    # --------------------------------------------------------- power (W)

    def _grade(self) -> float:
        """Fractional slope from the last POWER_GRADE_SPAN_M metres of travel."""
        ring = self._grade_ring
        if len(ring) < 2:
            return 0.0
        d0, a0 = ring[0]
        d1, a1 = ring[-1]
        span = d1 - d0
        if span < 5.0 or span > POWER_GRADE_SPAN_M * 2.0:
            return 0.0
        return (a1 - a0) / span

    def _update_power(self, dt: float) -> None:
        """Physics-based power estimate: rolling + aero + slope + accel."""
        v_ms = self._speed_ema / 3.6
        if v_ms < POWER_MIN_V_M_S:
            p = 0.0
        else:
            m = self.rider_mass_kg + self.bike_mass_kg
            grade = self._grade()
            p = (
                ROLL_COEFF * m * GRAVITY_M_S2 * v_ms
                + 0.5 * AIR_DENSITY_KG_M3 * AERO_CD * AERO_AREA_M2 * v_ms ** 3
                + m * GRAVITY_M_S2 * v_ms * grade
            )
            if self._prev_speed_ms is not None:
                a = (v_ms - self._prev_speed_ms) / max(1e-6, dt)
                if a > 0.0:
                    p += m * v_ms * a
            p = max(0.0, p)
        self._prev_speed_ms = v_ms
        self.power_w = p
        if p > self.max_power_w:
            self.max_power_w = p
        self._power_sum += p
        self._power_n += 1
        self.energy_j += p * max(0.0, dt)
        if self.collect_power_history:
            self.power_history.append(p)

        # --- 30s rolling average + NP accumulation --------------------------
        ring = self._pow_ring
        ring.append((self.elapsed_s, p))
        cutoff = self.elapsed_s - NP_WINDOW_S
        while ring and ring[0][0] < cutoff:
            ring.popleft()
        if ring:
            self.power_30s_w = sum(p0 for _, p0 in ring) / len(ring)
            self._np_acc += (self.power_30s_w ** 4) * dt
            self._np_dt += dt
            if self._np_dt > 0.0:
                self.np_w = (self._np_acc / self._np_dt) ** 0.25

    # ------------------------------------------------------------- coasting

    def _update_coasting(self, dt: float) -> None:
        ring = self._coast_ring
        ring.append((self.elapsed_s, self._speed_ema, self.distance_m, self._alt_ema))
        cutoff = self.elapsed_s - COAST_LOOKBACK_S
        while ring and ring[0][0] < cutoff:
            ring.popleft()
        if len(ring) < 2:
            return
        t_prev, s_prev, d_prev, a_prev = ring[0]
        if (
            self._speed_ema < COAST_SPEED_DROP * s_prev
            and self._speed_ema > COAST_MIN_SPEED_KPH
        ):
            d_run = self.distance_m - d_prev
            if d_run > 5.0 and a_prev is not None and self._alt_ema is not None:
                grade = (self._alt_ema - a_prev) / d_run * 100.0
            else:
                grade = 0.0
            if grade > COAST_MAX_DOWNHILL_GRADE:
                self.coasting_s += dt

    # -------------------------------------------------------- climb finder

    def _update_climbs(self, delta: float, d: float) -> None:
        ring = self._alt_ring
        ring.append((self.elapsed_s, self.distance_m, self._alt_ema))
        cutoff = self.elapsed_s - CLIMB_LOOKBACK_S
        while ring and ring[0][0] < cutoff:
            ring.popleft()

        c = self._climb
        if c is None:
            if (
                len(ring) >= 2
                and self._alt_ema - ring[0][2] >= CLIMB_START_RISE_M
            ):
                self._climb = {
                    "start_alt": ring[0][2],
                    "peak": self._alt_ema,
                    "start_dist": ring[0][1],
                    "peak_dist": self.distance_m,
                }
            return
        if self._alt_ema > c["peak"]:
            c["peak"] = self._alt_ema
            c["peak_dist"] = self.distance_m
        elif c["peak"] - self._alt_ema >= CLIMB_CLOSE_DROP_M:
            self._close_climb()
            self._climb = None

    def _close_climb(self) -> None:
        c = self._climb
        if c is None:
            return
        gain = c["peak"] - c["start_alt"]
        length = max(0.0, c["peak_dist"] - c["start_dist"])
        if gain >= CLIMB_GAIN_MIN_M and length >= CLIMB_MIN_LENGTH_M:
            gradient = gain / length * 100.0 if length > 0 else 0.0
            cat = climb_category(gradient, length)
            if cat:
                self.climbs.append(
                    Climb(
                        dist_start_m=c["start_dist"],
                        dist_end_m=c["peak_dist"],
                        gain_m=gain,
                        length_m=length,
                        avg_gradient_pct=gradient,
                        category=cat,
                    )
                )

    # ------------------------------------------------------------- reports

    def finalize_climbs(self) -> None:
        if self._climb is not None:
            self._close_climb()
            self._climb = None

    def snapshot(self) -> dict:
        """Live values for the handlebar screen."""
        avg_moving = (
            self.distance_m / self.moving_s * 3.6 if self.moving_s > 1.0 else 0.0
        )
        pace = (
            self.elapsed_s / 60.0 / (self.distance_m / 1000.0)
            if self.distance_m > 10.0
            else 0.0
        )
        return {
            "speed_kph": self._speed_ema,
            "distance_m": self.distance_m,
            "percent": min(100.0, self.distance_m / self.target_m * 100.0)
            if self.target_m > 0.0
            else 0.0,
            "elapsed_s": self.elapsed_s,
            "moving_s": self.moving_s,
            "stopped_s": self.stopped_s,
            "avg_kph": avg_moving,
            "pace": pace,
            "elev_gain_m": self.elev_gain_m,
            "elev_loss_m": self.elev_loss_m,
            "elev_delta_m": (
                self._alt_ema - self.start_alt
                if self._alt_ema is not None and self.start_alt is not None
                else 0.0
            ),
            "max_speed_kph": self.max_speed_kph,
            "fastest_km_speed_kph": self.fastest_km_speed_kph,
            "records": {
                m: {
                    "speed_kph": r["speed_kph"],
                    "time_s": r["time_s"],
                    "start_m": r.get("start_m", 0.0),
                    "end_m": r.get("end_m", 0.0),
                    "start_sec": r.get("start_sec", 0.0),
                    "end_sec": r.get("end_sec", 0.0),
                }
                for m, r in self.records.items()
            },
            "power_w": self.power_w,
            "power_30s_w": self.power_30s_w,
            "max_power_w": self.max_power_w,
            "np_w": self.np_w,
            "kcal": _kcal(self.energy_j),
            "coasting_s": self.coasting_s,
            "coasting_pct": (self.coasting_s / self.moving_s * 100.0)
            if self.moving_s > 0.0
            else 0.0,
            "climbs_count": len(self.climbs),
            "last_climb": self.climbs[-1].category if self.climbs else None,
            "suffer_score": self._suffer_score(),
            "left_m": max(0.0, self.target_m - self.distance_m),
            "target_m": self.target_m,
        }

    def _avg_power_w(self) -> float:
        """Average power over all fixes (approx. of time-average)."""
        if self._power_n <= 0:
            return 0.0
        return self._power_sum / self._power_n

    def _suffer_score(self) -> float:
        """TSS-style score without a power meter / HR strap.

        Intensity factor is estimated from average moving speed vs a
        reference speed, boosted by climbing volume. This is an approximation
        — with an HR or power sensor it should be replaced.
        """
        if self.moving_s <= 1.0 or self.distance_m <= 1.0:
            return 0.0
        avg_kph = self.distance_m / self.moving_s * 3.6
        if_ = max(0.05, min(1.6, avg_kph / SS_REF_SPEED_KPH))
        climb_boost = 1.0 + self.elev_gain_m / 500.0
        return round(self.moving_s / 60.0 * if_ * if_ * 100.0 * climb_boost, 1)

    def build_report(self) -> dict:
        """Full post-ride report (also used for the JSON export)."""
        self.finalize_climbs()
        st = self.snapshot()
        return {
            "started_at": self.start_ts.isoformat(timespec="seconds")
            if self.start_ts
            else None,
            "duration_s": round(self.elapsed_s, 1),
            "moving_s": round(self.moving_s, 1),
            "stopped_s": round(self.stopped_s, 1),
            "distance_m": round(self.distance_m, 1),
            "avg_speed_kph": round(st["avg_kph"], 2),
            "max_speed_kph": round(self.max_speed_kph, 2),
            "elevation_gain_m": round(self.elev_gain_m, 1),
            "elevation_loss_m": round(self.elev_loss_m, 1),
            "elev_delta_m": round(
                self._alt_ema - self.start_alt
                if self._alt_ema is not None and self.start_alt is not None
                else 0.0,
                1,
            ),
            "fastest_km_speed_kph": round(self.fastest_km_speed_kph, 2),
            "fastest_km_time_s": round(self.fastest_km_time_s, 1),
            "records": {
                m: {
                    "speed_kph": round(r["speed_kph"], 2),
                    "time_s": round(r["time_s"], 1),
                    "start_m": round(r.get("start_m", 0.0), 1),
                    "end_m": round(r.get("end_m", 0.0), 1),
                }
                for m, r in self.records.items()
            },
            "avg_power_w": round(self._avg_power_w(), 1),
            "max_power_w": round(self.max_power_w, 1),
            "np_w": round(self.np_w, 1),
            "kcal": round(_kcal(self.energy_j), 1),
            "coasting_s": round(self.coasting_s, 1),
            "coasting_percent_of_moving": round(st["coasting_pct"], 1),
            "suffer_score": st["suffer_score"],
            "climbs": [c.as_dict() for c in self.climbs],
            "speed_zones_s": {k: round(v, 1) for k, v in self.zones.items()},
            "points_count": len(self.points),
        }


def power_series(points: _Sequence[RidePoint], mass_kg: Optional[float] = None) -> List[float]:
    """Recompute the per-fix power curve from ride points (same math as live).

    Used by charts and exports after the ride, so the graph always matches
    what the handlebar screen showed.
    """
    eng = RideEngine()
    eng.collect_power_history = True
    if mass_kg is not None:
        eng.set_mass(rider_kg=mass_kg)
    for p in points:
        eng.add_fix(
            lat=p.lat,
            lon=p.lon,
            ele=p.ele,
            ts=p.ts,
            speed_ms=p.speed / 3.6 if p.speed else None,
        )
    return eng.power_history
