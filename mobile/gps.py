"""GPS provider built on the flet-geolocator service.

Two operating modes:
  * stream  - a continuous position stream served by the device OS. On
    Android it runs inside a **foreground service** (persistent
    notification, wake lock), on iOS it enables background location
    updates. This is what keeps the track recording alive with the
    screen off.
  * polling - legacy `get_current_position()` fallback (desktop, tests).


  cd K:\DIY\Egor_project\treker
.\.venv\Scripts\flet run mobile\main.py
"""
from __future__ import annotations

import asyncio
from typing import Awaitable, Callable, Optional

import flet as ft
import flet_geolocator as ftg

from mobile.session import GpsFix

FixHandler = Callable[[GpsFix], None]


class GpsProvider:
    def __init__(self) -> None:
        self._geo: Optional[ftg.Geolocator] = None
        self._page: Optional[ft.Page] = None
        self._streaming = False
        self._cb: Optional[FixHandler] = None
        self.permission_ok = False
        self.last_error = ""
        try:
            ftg.Geolocator  # noqa: B018 - verify the package is importable
            self.available = True
        except Exception:
            self.available = False

    # ------------------------------------------------------------ lifecycle

    def attach(self, page: ft.Page) -> None:
        """Create the Geolocator service with platform background settings.

        Must be called once with the live Page so the control can be
        attached to the service registry.
        """
        self._page = page
        android = ftg.GeolocatorAndroidConfiguration(
            accuracy=ftg.GeolocatorPositionAccuracy.BEST_FOR_NAVIGATION,
            distance_filter=1,
            interval_duration=ft.Duration(milliseconds=1000),
            use_msl_altitude=True,
            foreground_notification_config=ftg.ForegroundNotificationConfiguration(
                notification_title="Ridefolio записывает трек",
                notification_text="Фоновый GPS активен, экран можно выключить",
                notification_channel_name="Ridefolio GPS",
                notification_enable_wake_lock=True,
                notification_set_ongoing=True,
            ),
        )
        ios = ftg.GeolocatorIosConfiguration(
            accuracy=ftg.GeolocatorPositionAccuracy.BEST,
            distance_filter=1,
            activity_type=ftg.GeolocatorIosActivityType.FITNESS,
            pause_location_updates_automatically=False,
            allow_background_location_updates=True,
            show_background_location_indicator=True,
        )
        self._geo = ftg.Geolocator(
            configuration=android,
            on_position_change=self._on_position,
            on_error=self._on_error,
        )
        # the iOS configuration is applied automatically by the plugin;
        # keeping the object around documents intent on all platforms
        self._ios_cfg = ios

    def _on_error(self, e) -> None:
        self.last_error = str(getattr(e, "data", e))[:200]

    def _on_position(self, e: ftg.GeolocatorPositionChangeEvent) -> None:
        p = e.position
        if p is None or p.latitude is None or p.longitude is None:
            return
        fix = GpsFix(
            lat=float(p.latitude),
            lon=float(p.longitude),
            ele=float(p.altitude) if p.altitude is not None else None,
            speed_ms=float(p.speed) if p.speed else None,
            ts=p.timestamp,
            accuracy_m=float(p.accuracy) if p.accuracy else None,
            heading=float(p.heading) if p.heading is not None else None,
        )
        if self._cb is not None:
            try:
                self._cb(fix)
            except Exception:
                pass

    def start_stream(self, on_fix: FixHandler) -> bool:
        """Start the background position stream (foreground service)."""
        if self._page is None or self._geo is None or not self.available:
            return False
        if self._streaming:
            return True
        self._cb = on_fix
        self._page.services.append(self._geo)
        self._streaming = True
        return True

    def stop_stream(self) -> None:
        """Stop the stream and release the foreground service."""
        if self._page is not None and self._geo is not None and self._streaming:
            try:
                self._page.services.remove(self._geo)
            except ValueError:
                pass
            self._streaming = False
            self._cb = None

    @property
    def streaming(self) -> bool:
        return self._streaming

    # ---------------------------------------------------------- permissions

    async def check_permission(self) -> bool:
        if not self.available or self._geo is None:
            return False
        try:
            status = await asyncio.wait_for(
                self._geo.get_permission_status(), timeout=10
            )
            self.permission_ok = status in (
                ftg.GeolocatorPermissionStatus.ALWAYS,
                ftg.GeolocatorPermissionStatus.WHILE_IN_USE,
            )
            return self.permission_ok
        except Exception:
            return False

    async def request_permission(self, want_background: bool = True) -> bool:
        """Request location permission; for Android also ask for "Always".

        Returns True when background-capable permission is granted
        (Android: ALWAYS; iOS: ALWAYS / WHILE_IN_USE is the max that iOS
        offers without extra entitlements).
        """
        if not self.available or self._geo is None:
            return False
        try:
            await asyncio.wait_for(self._geo.request_permission(), timeout=30)
        except Exception:
            pass
        if want_background:
            # Android shows the "allow all the time" dialog on a repeated
            # request after the first grant.
            try:
                status = await asyncio.wait_for(
                    self._geo.request_permission(), timeout=30
                )
            except Exception:
                status = ftg.GeolocatorPermissionStatus.WHILE_IN_USE
            self.permission_ok = status == ftg.GeolocatorPermissionStatus.ALWAYS
            return self.permission_ok
        return await self.check_permission()

    async def is_service_enabled(self) -> bool:
        if not self.available or self._geo is None:
            return False
        try:
            return bool(await self._geo.is_location_service_enabled())
        except Exception:
            return False

    # ------------------------------------------------------------ fallback

    async def get_fix(self) -> Optional[GpsFix]:
        """One-shot fix (polling fallback, mainly for desktop/testing)."""
        if not self.available or self._geo is None or not self.permission_ok:
            return None
        try:
            pos = await asyncio.wait_for(
                self._geo.get_current_position(), timeout=6
            )
            if pos is None or pos.latitude is None or pos.longitude is None:
                return None
            return GpsFix(
                lat=float(pos.latitude),
                lon=float(pos.longitude),
                ele=float(pos.altitude) if pos.altitude is not None else None,
                speed_ms=float(pos.speed) if pos.speed else None,
                ts=pos.timestamp,
                accuracy_m=float(pos.accuracy) if pos.accuracy else None,
                heading=float(pos.heading) if pos.heading is not None else None,
            )
        except Exception:
            return None

    # ---------------------------------------------------- cached position

    async def last_known_fix(self) -> Optional[GpsFix]:
        """Последняя известная координата без включения GPS-приёмника.

        Cheap: Android возвращает кэш провайдера, приёмник не просыпается,
        аккумулятор не тратится. Используется навигатором до старта записи.
        """
        if not self.available or self._geo is None or not self.permission_ok:
            return None
        try:
            pos = await asyncio.wait_for(
                self._geo.get_last_known_position(), timeout=5
            )
            if pos is None or pos.latitude is None or pos.longitude is None:
                return None
            return GpsFix(
                lat=float(pos.latitude),
                lon=float(pos.longitude),
                ele=float(pos.altitude) if pos.altitude is not None else None,
                speed_ms=float(pos.speed) if pos.speed else None,
                ts=pos.timestamp,
                accuracy_m=float(pos.accuracy) if pos.accuracy else None,
                heading=float(pos.heading) if pos.heading is not None else None,
            )
        except Exception:
            return None
