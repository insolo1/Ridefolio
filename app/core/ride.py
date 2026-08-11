from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import List, Optional


@dataclass
class RidePoint:
    sec: float = 0.0
    lat: float = 0.0
    lon: float = 0.0
    ele: float = 0.0
    speed: float = 0.0
    dist: float = 0.0
    ts: Optional[datetime] = None


@dataclass
class Ride:
    name: str = ""
    source: str = ""
    started_at: Optional[datetime] = None
    points: List[RidePoint] = field(default_factory=list)