from __future__ import annotations

import math
import random
from dataclasses import dataclass

from app.core.config import HOME

LOOP_RADIUS_M = 1400.0
LOOP_LENGTH_M = 2 * math.pi * LOOP_RADIUS_M
BASE_ELEVATION_M = 120.0


@dataclass
class SimState:
    speed_kph: float
    distance_m: float
    elevation_m: float
    finished: bool


class RideSimulator:
    def __init__(self, target_km: float = 50.0):
        self.target_m = max(10.0, target_km * 1000.0)
        self.reset()

    def reset(self) -> None:
        self.distance_m = 0.0
        self.speed_ms = 26.0 / 3.6
        self._phase = random.uniform(0.0, math.tau)

    def loop_offset(self) -> float:
        return math.fmod(self.distance_m, LOOP_LENGTH_M)

    def elevation_at(self, offset: float) -> float:
        return (
            BASE_ELEVATION_M
            + 14.0 * math.sin(offset / 420.0)
            + 10.0 * math.sin(offset / 900.0 + 1.7)
        )

    def project(self, distance_m: float) -> tuple[float, float]:
        angle = distance_m / LOOP_RADIUS_M
        d_lat = LOOP_RADIUS_M * math.cos(angle) / 111_320.0
        d_lon = (
            LOOP_RADIUS_M
            * math.sin(angle)
            / (111_320.0 * math.cos(math.radians(HOME["lat"])))
        )
        return HOME["lat"] + d_lat, HOME["lon"] + d_lon

    def step(self, dt: float) -> SimState:
        if dt <= 0:
            dt = 0.05
        self._phase += dt / 6.0
        target_kph = (
            25.0
            + 4.5 * math.sin(self._phase * 0.85)
            + 3.5 * math.sin(self._phase * 2.1 + 1.3)
            + random.uniform(-1.5, 1.5)
        )
        target_ms = target_kph / 3.6
        self.speed_ms += (target_ms - self.speed_ms) * min(1.0, dt / 2.5)

        prev_ele = self.elevation_at(self.loop_offset())
        self.distance_m += self.speed_ms * dt
        ele = self.elevation_at(self.loop_offset())
        step_m = self.speed_ms * dt
        grade = (ele - prev_ele) / step_m if step_m > 0.1 else 0.0
        if grade > 0:
            self.speed_ms *= max(0.72, 1.0 - grade * 1.2)
        else:
            self.speed_ms *= min(1.12, 1.0 - grade * 0.5)
        self.speed_ms = min(42.0 / 3.6, max(8.0 / 3.6, self.speed_ms))

        return SimState(
            speed_kph=self.speed_ms * 3.6,
            distance_m=self.distance_m,
            elevation_m=ele,
            finished=self.distance_m >= self.target_m,
        )