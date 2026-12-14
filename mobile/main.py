"""Ridefolio Mobile — автономный велокомпьютер (Flet, OLED dark theme).

Экран «На руле»: огромная скорость, дистанция, набор высоты, moving time,
быстрейший километр, свободный ход, детектор подъёмов, мигающий индикатор
записи, WakeLock + фоновый GPS (foreground service на Android).

После финиша: итоговый экран с графиками (matplotlib → PNG), списком
подъёмов, зонами скорости и экспортом GPX + JSON (сохранение / Share Sheet).
"""
from __future__ import annotations

import asyncio
import math
import os
import shutil
import sys
import time
from datetime import datetime
from pathlib import Path


def _find_project_root() -> Path:
    """Locate the repo root (contains the `app` package).

    Works from the repo, from an IDE that copies main.py into a temp dir,
    and inside a packaged APK (where `app` sits next to `mobile`).
    """
    here = Path(__file__).resolve()
    candidates = [
        here.parent.parent,                    # repo root (mobile/..)
        Path.cwd(),
        Path(sys.argv[0]).resolve().parent,
        Path(sys.argv[0]).resolve().parent.parent,
        here.parent / ".." / "app",            # APK: mobile/app structure
        here.parent / "app",                   # APK: mobile/app structure
    ]
    for cand in candidates:
        cand = cand.resolve()
        if (cand / "app").is_dir():
            return cand
        # In APK, mobile and app are siblings at root of zip
        if (cand / "mobile").is_dir() and (cand / "app").is_dir():
            return cand
    # Fallback: assume we're in mobile/ and app is sibling
    return here.parent.parent


ROOT = _find_project_root()
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import flet as ft
from flet.controls.services.storage_paths import StoragePaths

import mobile.compat  # noqa: F401  (патч open() для zip-упаковки Android)

import math

import app.core.config as cfg
import app.core.database as db
import app.core.heatmap_builder as hb
import app.core.map_renderer as mr
from app.core.gpx_service import parse_gpx
from app.core.map_labels import draw_place_labels

from mobile.charts import (
    render_elevation_chart,
    render_gradient_histogram,
    render_kcal_chart,
    render_power_chart,
    render_rides_distance,
    render_rides_speed,
    render_ride_map,
    render_speed_chart,
)
from mobile import online_route
from mobile.exporter import export_ride, write_gpx, write_json_report
from mobile.gps import GpsProvider
from mobile.session import RideSession
from mobile.theme import CHART_BG, COLORS, MAP
from mobile.tts import Announcer

C = COLORS


def fmt_dur(s: float) -> str:
    s = int(s)
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}"


def fmt_pace(pace: float) -> str:
    if pace <= 0:
        return "--:--"
    m = int(pace)
    s = int(round((pace - m) * 60))
    if s == 60:
        m += 1
        s = 0
    return f"{m}:{s:02d}"


def fmt_gap(s: float) -> str:
    """Time gap for ghost/pacemaker: '3:05' or '12 с'."""
    s = abs(s)
    if s < 60:
        return f"{s:.0f} с"
    m, sec = divmod(int(s), 60)
    return f"{m}:{sec:02d}"


def _glass_bg(opacity: float = 0.72) -> str:
    """Полупрозрачное «стекло» для карточек поверх угольного фона."""
    return ft.Colors.with_opacity(opacity, C["glass"])


def _card(content, bgcolor=None, expand=None, radius=20) -> ft.Container:
    return ft.Container(
        bgcolor=bgcolor if bgcolor is not None else _glass_bg(),
        border=ft.Border.all(1, ft.Colors.with_opacity(0.07, "#FFFFFF")),
        border_radius=radius,
        padding=14,
        expand=expand,
        content=content,
    )


def _metric(label: str, value_txt, big: int = 22, unit: str = "") -> ft.Container:
    return _card(
        ft.Column(
            [
                ft.Text(label, size=11, color=C["muted"]),
                ft.Row(
                    [
                        value_txt,
                        ft.Text(unit, size=12, color=C["muted"]) if unit else ft.Text(""),
                    ],
                    spacing=3,
                    vertical_alignment=ft.CrossAxisAlignment.END,
                ),
            ],
            spacing=2,
        ),
        expand=True,
    )


def _field(
    label: str,
    value: str = "",
    width: int | None = None,
    visible: bool = True,
    hint: str = "",
    keyboard=None,
    on_submit=None,
    on_blur=None,
) -> ft.TextField:
    """Тёмное поле ввода в стиле приложения."""
    return ft.TextField(
        label=label,
        value=value,
        width=width,
        visible=visible,
        hint_text=hint,
        dense=True,
        keyboard_type=keyboard or ft.KeyboardType.TEXT,
        text_style=ft.TextStyle(color=C["text"], size=13),
        label_style=ft.TextStyle(color=C["muted"], size=11),
        hint_style=ft.TextStyle(color=C["muted"], size=11),
        border_color=C["border"],
        focused_border_color=C["accent"],
        cursor_color=C["accent"],
        border_radius=12,
        on_submit=on_submit,
        on_blur=on_blur,
    )


def _switch(label: str = "", value: bool = False, on_change=None, disabled: bool = False) -> ft.Switch:
    """Стильный неоновый переключатель вместо стандартного."""
    return ft.Switch(
        label=label,
        value=value,
        disabled=disabled,
        on_change=on_change,
        active_color=C["bg"],
        active_track_color=C["accent"],
        inactive_thumb_color=C["muted"],
        inactive_track_color=C["border"],
        label_text_style=ft.TextStyle(color=C["text"], size=13),
    )


def follow_camera(
    me_lat: float,
    me_lon: float,
    cos_lat: float,
    size_px,
    live_speed_ms=None,
    fallback_speed_kph: float = 0.0,
    ride_coords=None,
    route_coords=None,
    me_heading=None,
):
    """Кадр камеры, следующей за «Я»: (lat0, lat1, lon0, lon1).

    Чем выше скорость — тем шире коридор вперёд (грунт 450 м..2,2 км).
    При остановке взгляд направлен вперёд по маршруту, «я» чуть ниже
    центра кадра, чтобы дорога впереди не упиралась в край экрана.
    Вынесено в чистую функцию, чтобы приближение было покрыто тестом.
    """
    cy, cx = me_lat, me_lon
    spd_kph = fallback_speed_kph
    if live_speed_ms:
        spd_kph = float(live_speed_ms) * 3.6
    rc = ride_coords or []
    if spd_kph <= 0.0 and len(rc) >= 2:
        d_lat = cy - rc[-2][0]
        d_lon = (cx - rc[-2][1]) * cos_lat
        spd_kph = math.hypot(d_lon, d_lat) * 111320.0 * 3.6
    ground_w_m = min(1400.0, max(240.0, 150.0 + spd_kph * 16.0))
    half_w = (ground_w_m / 2.0) / (111320.0 * max(cos_lat, 1e-6))
    half_h = half_w * (size_px[1] / size_px[0])
    fx, fy = 0.0, 0.0
    if me_heading is not None:
        hrad = math.radians(me_heading)
        fx, fy = math.sin(hrad), math.cos(hrad)
    elif len(rc) >= 3:
        dlat = cy - rc[-3][0]
        dlon = (cx - rc[-3][1]) * cos_lat
        n = math.hypot(dlon, dlat)
        if n > 5e-6:
            fx, fy = dlon / n, dlat / n
    if fx == 0.0 and fy == 0.0 and route_coords and rc:
        # стоим на месте — смотрим вперёд по маршруту
        last_lat, last_lon = rc[-1]
        best_i, best_d = 0, float("inf")
        for i, (la, lo) in enumerate(route_coords):
            dd = (la - last_lat) ** 2 + (lo - last_lon) ** 2
            if dd < best_d:
                best_d, best_i = dd, i
        nxt_i = min(best_i + 2, len(route_coords) - 1)
        dlon = (route_coords[nxt_i][1] - last_lon) * cos_lat
        dlat = route_coords[nxt_i][0] - last_lat
        n = math.hypot(dlon, dlat)
        if n > 1e-7:
            fx, fy = dlon / n, dlat / n
    # «я» в кадре: по горизонтали по центру, по вертикали чуть ниже
    px_frac = 0.5 - fx * 0.06
    py_frac = 0.5 - fy * 0.15
    c_lon = cx - (px_frac - 0.5) * (half_w * 2.0)
    c_lat = cy - (py_frac - 0.5) * (half_h * 2.0)
    return (c_lat - half_h, c_lat + half_h, c_lon - half_w, c_lon + half_w)


class RidefolioApp:
    def __init__(self, page: ft.Page, data_dir: Path) -> None:
        self.page = page
        self.data_dir = data_dir
        self.export_dir = data_dir / "export"
        self.session = RideSession(target_km=25.0)
        self.recording = False
        self.gps_mode = False
        self.gps = GpsProvider()
        self.share = ft.Share()
        self.picker = ft.FilePicker()
        self.wakelock = ft.Wakelock()
        self.target_km = 25.0
        self._last_ride = None
        self._last_report = None
        self._last_base = ""
        self._detail_ride_id: int | None = None
        self._detail_speed_img: ft.Image | None = None
        self._detail_ele_img: ft.Image | None = None
        self._detail_power_img: ft.Image | None = None
        self._ghost_rides: list[dict] = []  # {id, name, points, color}
        self._ghost_seq = 0
        self._route_points = None
        self._route_labels: list[tuple] = []  # (lat, lon, name)
        self._rider_kg: float = 77.0
        self._bike_kg: float = 13.0
        self._tiles_dir = data_dir / "tiles"
        self._basemap_cache: dict = {}
        self._basemap_pending: set = set()
        self._nav_zoom = 1.0  # масштаб кадра навигатора (1.0 — весь маршрут)
        self._announcer = Announcer()
        self._last_speak_km = -1
        self.goals: list = []  # {id, name, dist_km, color, time_s|None}
        self._goal_seq = 0
        self._saved_id = 0
        self._route_name = ""
        self._last_map_ts = 0.0
        self._map_rendering = False
        self._live_fix = None                 # последний известный GPS-фикс (маркер «Я»)
        self._live_fix_loop_running = False
        self._chart_seq = 0
        self._record_km = 5.0
        self._label_cache: dict = {}
        self._places_cache: dict = {}
        self._places_pending: set = set()
        self._roads_cache: dict = {}      # ключ -> [(kind, [(lat, lon)...]), ...]
        self._roads_queue: list = []      # (key, bbox) — фоновые запросы дорог
        self._roads_busy: set = set()     # ключи уже в очереди/в загрузке
        self._roads_worker_running = False
        self._features_cache: dict = {}   # ключ -> [(kind, [(lat, lon)...], closed)]
        self._features_queue: list = []
        self._features_busy: set = set()
        self._features_worker_running = False
        # камера карты: следим за «Я» или свободный обзор (панорама/зум)
        self._map_follow = True
        self._map_center: tuple | None = None   # (lat, lon) при свободном обзоре
        self._map_span: float | None = None     # высота кадра в градусах
        self._cam_bounds: tuple | None = None   # (lat0, lat1, lon0, lon1)
        self._pan_dx = 0.0
        self._pan_dy = 0.0
        self._pinch_span: float | None = None
        self._map_dirty = False
        self._last_pan_render = 0.0

    # ------------------------------------------------------------- setup

    async def setup(self) -> None:
        page = self.page
        page.title = "Ridefolio"
        mobile.compat.fix_matplotlib()  # Android: mpl-data из zip → реальная папка
        page.on_error = self._on_error
        page.theme_mode = ft.ThemeMode.DARK
        page.bgcolor = C["bg"]
        page.padding = 8
        page.navigation_bar = ft.NavigationBar(
            bgcolor=C["card"],
            indicator_color=ft.Colors.with_opacity(0.18, C["accent"]),
            selected_index=0,
            on_change=self._on_tab,
            destinations=[
                ft.NavigationBarDestination(
                    icon=ft.Icons.DIRECTIONS_BIKE, label="Тренировка"
                ),
                ft.NavigationBarDestination(
                    icon=ft.Icons.SCHEDULE, label="История"
                ),
                ft.NavigationBarDestination(
                    icon=ft.Icons.BAR_CHART, label="Графики"
                ),
                ft.NavigationBarDestination(icon=ft.Icons.MAP, label="Карта"),
            ],
        )
        page.services.append(self.picker)  # FilePicker — Service, не overlay-виджет
        page.services.append(self.share)
        self.gps.attach(page)
        self._announcer = Announcer(page)

        self.tabs = [
            self._build_train_tab(),
            self._build_history_tab(),
            self._build_stats_tab(),
            self._build_map_tab(),
        ]
        page.add(ft.Stack(self.tabs, expand=True))
        page.update()

        self._refresh_ghost_options()
        self._refresh_route_options()
        if self.gps.available:
            page.run_task(self._init_permission)
        page.run_task(self._loop)
        if os.environ.get("RIDEFOLIO_AUTOTEST") or os.environ.get("TREKER_AUTOTEST"):
            page.run_task(self._autotest)

    GHOST_COLORS = ("#FF9F0A", "#FF6B6B", "#4DA3FF", "#C678DD", "#FFD60A")

    def _refresh_ghost_options(self) -> None:
        """Drop rivals whose rides were deleted; refresh the chips."""
        ids = {m["id"] for m in db.RideDatabase.list_rides()}
        self._ghost_rides = [
            g for g in self._ghost_rides if g["id"] < 0 or g["id"] in ids
        ]
        self._refresh_ghost_chips()
        if not self._ghost_rides:
            self.ghost_switch.value = False
            self.ghost_gap_txt.value = "Призрак: сначала запишите поездку"
            self.race_txt.value = "Гонка не начата"
            self.race_txt.color = C["muted"]
        self.page.update()

    def _refresh_ghost_chips(self) -> None:
        chips = []
        for g in self._ghost_rides:
            chips.append(
                ft.Chip(
                    label=ft.Text(g["name"], size=11, color=C["text"]),
                    bgcolor=ft.Colors.with_opacity(0.16, g["color"]),
                    delete_icon_color=g["color"],
                    on_delete=lambda e, gid=g["id"]: self._remove_ghost(gid),
                )
            )
        self.ghost_chips.controls = chips
        self.ghost_count_txt.value = (
            f"Соперников: {len(self._ghost_rides)}" if self._ghost_rides
            else "Соперники не выбраны"
        )

    async def _autotest(self) -> None:
        await asyncio.sleep(3)
        # своя цель из поля ввода
        self.target_field.value = "42.5"
        self._on_target_field()
        assert abs(self.target_km - 42.5) < 1e-6, self.target_km
        self._set_target(1.0)
        # свой рекорд: 100 м, чтобы успеть набрать за автотест
        self.record_field.value = "0.1"
        self._on_record_set()
        assert abs(self._record_km - 0.1) < 1e-9, self._record_km
        self.session.set_target(1.0)
        self.session.set_record_distance(self._record_km)
        self.session.begin()
        self.recording = True
        for _ in range(18):
            await asyncio.sleep(1)
            self.session.tick(1.0)
            self._update_train()
        rec = self.session.state()["records"].get(100, {})
        assert rec.get("speed_kph", 0.0) > 0.0, "свой рекорд не посчитан"
        assert rec.get("end_m", 0.0) > rec.get("start_m", 0.0)
        await self._finish(save=True)
        # диалог выбора соперников (поиск + мультивыбор)
        self._open_ghost_picker()
        await asyncio.sleep(0.5)
        self.page.pop_dialog()
        self.page.update()
        # ручной призрак: длина заезда + средняя скорость
        self.ghost_speed_field.value = "30"
        self.ghost_dist_field.value = "40"
        self._on_add_custom_ghost(None)
        assert any(g["id"] < 0 for g in self._ghost_rides), "ручной призрак не добавился"
        self._clear_ghosts(None)
        assert not self._ghost_rides
        self.tabs[0].visible = False
        self.tabs[1].visible = True
        self._refresh_history()
        metas = db.RideDatabase.list_rides()
        if metas:
            self._open_ride(metas[0]["id"])
            await asyncio.sleep(5)
        self.tabs[1].visible = False
        self.tabs[2].visible = True
        await self._refresh_stats()
        self.tabs[2].visible = False
        self.tabs[3].visible = True
        await self._refresh_map()
        # навигатор: маршрут = последняя поездка
        metas = db.RideDatabase.list_rides()
        if metas:
            ride0 = db.RideDatabase.load_ride(metas[0]["id"])
            if ride0 and ride0.points:
                self._route_points = ride0.points
                self._route_name = "Автотест"
                self._update_route_ui()
                self.tabs[3].visible = False
                self.tabs[0].visible = True
                self.route_view.visible = True
                self.page.update()
                await self._render_train_map()
                await asyncio.sleep(1)
                self.route_view.visible = False
                self.page.update()
        print("AUTOTEST OK", flush=True)
        marker = os.environ.get("RIDEFOLIO_AUTOTEST_MARKER") or os.environ.get(
            "TREKER_AUTOTEST_MARKER"
        )
        if marker:
            Path(marker).write_text("OK", encoding="utf-8")

    async def _init_permission(self) -> None:
        await self.gps.check_permission()

    # ------------------------------------------------------ training tab

    def _build_train_tab(self) -> ft.Container:
        # --- goal progress line (instead of the old ring) ------------------
        self.goal_next_txt = ft.Text("Цель: ещё нет", size=13, color=C["muted"])
        self.goal_line = ft.Row(
            [ft.Container(bgcolor=C["card"], border_radius=5, expand=True)],
            spacing=2,
            height=12,
        )
        self.ring_pct = ft.Text("0%", size=34, weight=ft.FontWeight.BOLD, color=C["text"])
        self.ring_dist = ft.Text("0.00 / 25 км", size=13, color=C["muted"])
        self.goal_chips = ft.Row(spacing=4, wrap=True)

        # --- huge live numbers ---------------------------------------------
        self.speed_txt = ft.Text("0.0", size=88, weight=ft.FontWeight.BOLD, color=C["text"])

        self.dist_txt = ft.Text("0.00", size=24, weight=ft.FontWeight.BOLD, color=C["text"])
        self.ascent_delta_txt = ft.Text("0", size=24, weight=ft.FontWeight.BOLD, color=C["text"])
        self.ascent_gain_txt = ft.Text("+0 / -0", size=11, color=C["muted"])
        self.power_txt = ft.Text("0", size=24, weight=ft.FontWeight.BOLD, color=C["text"])
        self.power_30s_txt = ft.Text("", size=11, color=C["muted"])
        self.time_txt = ft.Text("0:00", size=24, weight=ft.FontWeight.BOLD, color=C["text"])
        self.moving_txt = ft.Text("0:00", size=24, weight=ft.FontWeight.BOLD, color=C["text"])
        self.coast_txt = ft.Text("0%", size=24, weight=ft.FontWeight.BOLD, color=C["text"])
        self.rec1_txt = ft.Text("--", size=20, weight=ft.FontWeight.BOLD, color=C["text"])
        self.rec5_txt = ft.Text("--", size=20, weight=ft.FontWeight.BOLD, color=C["text"])
        self.rec10_txt = ft.Text("--", size=20, weight=ft.FontWeight.BOLD, color=C["text"])
        self.kcal_txt = ft.Text("0", size=24, weight=ft.FontWeight.BOLD, color=C["accent"])
        self.hr_txt = ft.Text("--", size=24, weight=ft.FontWeight.BOLD, color=C["muted"])
        self.hr_note_txt = ft.Text("нужен датчик", size=11, color=C["muted"])

        row1 = ft.Row(
            spacing=6,
            controls=[
                _metric("Дистанция", self.dist_txt, unit="км"),
                _metric(
                    "Высота",
                    ft.Column(
                        [self.ascent_delta_txt, self.ascent_gain_txt],
                        spacing=0,
                        horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    unit="м",
                ),
                _metric(
                    "Мощность",
                    ft.Column(
                        [self.power_txt, self.power_30s_txt],
                        spacing=0,
                        horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    unit="Вт",
                ),
            ],
        )
        row2 = ft.Row(
            spacing=6,
            controls=[
                _metric("Время", self.time_txt),
                _metric("В движении", self.moving_txt),
                _metric("Свободный ход", self.coast_txt),
            ],
        )
        row3 = ft.Row(
            spacing=6,
            controls=[
                _metric("Рекорд 1 км", self.rec1_txt, big=20, unit="км/ч"),
                _metric("Рекорд 5 км", self.rec5_txt, big=20, unit="км/ч"),
                _metric("Рекорд 10 км", self.rec10_txt, big=20, unit="км/ч"),
            ],
        )

        # --- свой рекорд: сам выбираешь длину отрезка -----------------------
        self.rec_custom_txt = ft.Text(
            "--", size=20, weight=ft.FontWeight.BOLD, color=C["accent"]
        )
        self.rec_custom_note = ft.Text(
            "укажите длину отрезка", size=10, color=C["muted"]
        )
        self.record_field = _field(
            "Рекорд, км",
            value="5",
            width=110,
            keyboard=ft.KeyboardType.NUMBER,
            on_submit=self._on_record_set,
        )
        self.record_btn = ft.FilledTonalButton(
            "Засечь",
            icon=ft.Icons.TIMER_OUTLINED,
            tooltip="Считать лучший отрезок заданной длины (с какого по какой км)",
            on_click=self._on_record_set,
        )
        row3b = ft.Row(
            spacing=6,
            controls=[
                _metric(
                    "Свой рекорд",
                    ft.Column(
                        [self.rec_custom_txt, self.rec_custom_note],
                        spacing=0,
                        horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    unit="км/ч",
                ),
                _card(
                    ft.Column(
                        [
                            ft.Row(
                                [self.record_field, self.record_btn],
                                spacing=6,
                                wrap=True,
                                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                            ),
                            ft.Text(
                                "Лучший отрезок этой длины: подпишем «с … по … км» "
                                "на графиках и в карте",
                                size=10,
                                color=C["muted"],
                            ),
                        ],
                        spacing=4,
                    ),
                    expand=True,
                ),
            ],
        )
        row4 = ft.Row(
            spacing=6,
            controls=[
                _metric(
                    "Калории",
                    ft.Column(
                        [
                            self.kcal_txt,
                            ft.Text("ккал · по мощности", size=10, color=C["muted"]),
                        ],
                        spacing=0,
                        horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                ),
                _metric(
                    "Пульс",
                    ft.Column(
                        [self.hr_txt, self.hr_note_txt],
                        spacing=0,
                        horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                ),
            ],
        )

        # --- GPS / recording status -----------------------------------------
        self.rec_dot = ft.Container(
            width=14, height=14, bgcolor=C["accent"], border_radius=7, opacity=1.0
        )
        self.rec_txt = ft.Text("ЗАПИСЬ", size=12, weight=ft.FontWeight.BOLD, color=C["accent"])
        self.gps_status = ft.Text("GPS: выключен", size=12, color=C["muted"])
        self.climb_badge = ft.Container(
            visible=False,
            bgcolor=C["card"],
            border_radius=10,
            padding=ft.padding.Padding.symmetric(vertical=6, horizontal=10),
            content=ft.Text("", size=12, weight=ft.FontWeight.BOLD, color=C["yellow"]),
        )
        self.gps_switch = _switch("GPS", on_change=self._on_gps_toggle)

        gps_card = _card(
            ft.Column(
                [
                    ft.Row(
                        [
                            self.rec_dot,
                            self.rec_txt,
                            ft.Text("", expand=True),
                            self.climb_badge,
                            self.gps_switch,
                        ],
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    self.gps_status,
                ],
                spacing=4,
            )
        )

        # --- rivals: призраки (из поездок или ручные) ----------------------
        self.ghost_switch = _switch("Призраки", on_change=self._on_ghost_toggle)
        self.ghost_mode = ft.RadioGroup(
            content=ft.Row(
                [
                    ft.Radio(value="ride", label="Из поездки"),
                    ft.Radio(value="custom", label="Ручной: длина + ср. скорость"),
                ],
                spacing=10,
                wrap=True,
            ),
            value="ride",
            on_change=self._on_ghost_mode_change,
        )
        self.ghost_pick_btn = ft.FilledTonalButton(
            "Из истории",
            icon=ft.Icons.ADD,
            tooltip="Выбрать тренировки-соперники (можно несколько)",
            on_click=self._open_ghost_picker,
        )
        self.ghost_add_custom_btn = ft.FilledTonalButton(
            "Добавить",
            icon=ft.Icons.ADD,
            visible=False,
            tooltip="Добавить соперника с заданной длиной и средней скоростью",
            on_click=self._on_add_custom_ghost,
        )
        self.ghost_clear_btn = ft.IconButton(
            ft.Icons.DELETE_SWEEP,
            tooltip="Убрать всех соперников",
            on_click=self._clear_ghosts,
        )
        self.ghost_count_txt = ft.Text("Соперники не выбраны", size=11, color=C["muted"])
        self.ghost_chips = ft.Row(spacing=4, wrap=True)
        self.ghost_list_txt = ft.Text("", size=11, color=C["muted"])
        self.ghost_speed_field = _field(
            "Ср. скорость, км/ч",
            value="25",
            width=130,
            visible=False,
            keyboard=ft.KeyboardType.NUMBER,
        )
        self.ghost_dist_field = _field(
            "Длина заезда, км",
            value="",
            width=150,
            visible=False,
            hint="без лимита",
            keyboard=ft.KeyboardType.NUMBER,
        )
        self.ghost_fields_hint = ft.Text(
            "Пусто = призрак едет без лимита дистанции",
            size=10, color=C["muted"], visible=False,
        )
        self.ghost_gap_txt = ft.Text(
            "Призраки: добавьте соперников", size=12, color=C["muted"]
        )
        self.ghost_go_btn = ft.OutlinedButton(
            "Запустить призраков",
            icon=ft.Icons.START,
            tooltip="Начать гонку со всеми призраками с текущей точки",
            on_click=self._on_ghost_go,
        )
        self.race_txt = ft.Text("Гонка не начата", size=12, color=C["muted"])
        self.voice_btn = ft.IconButton(
            ft.Icons.RECORD_VOICE_OVER,
            tooltip="Голосом: статус гонки",
            on_click=self._on_voice,
        )
        self.rider_mass_field = _field(
            "Райдер, кг", value="77", width=120,
            keyboard=ft.KeyboardType.NUMBER,
        )
        self.bike_mass_field = _field(
            "Велосипед, кг", value="13", width=120,
            keyboard=ft.KeyboardType.NUMBER,
        )
        rival_card = _card(
            ft.Column(
                [
                    ft.Row(
                        [
                            self.ghost_switch,
                            ft.Container(expand=True),
                            self.voice_btn,
                        ],
                        spacing=6,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    self.ghost_mode,
                    ft.Row(
                        [
                            self.ghost_pick_btn,
                            self.ghost_add_custom_btn,
                            self.ghost_clear_btn,
                        ],
                        spacing=6,
                        wrap=True,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    ft.Row(
                        [self.ghost_speed_field, self.ghost_dist_field],
                        spacing=6,
                        wrap=True,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    self.ghost_fields_hint,
                    self.ghost_count_txt,
                    self.ghost_chips,
                    self.ghost_gap_txt,
                    self.ghost_list_txt,
                    ft.Row(
                        [self.ghost_go_btn, self.race_txt],
                        spacing=6,
                        wrap=True,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    ft.Row(
                        [
                            self.rider_mass_field,
                            self.bike_mass_field,
                            ft.FilledButton(
                                "Применить",
                                icon=ft.Icons.SCALE,
                                on_click=self._on_mass_apply,
                                style=ft.ButtonStyle(shape=ft.RoundedRectangleBorder(radius=10)),
                            ),
                        ],
                        spacing=6,
                        wrap=True,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                ],
                spacing=6,
            )
        )

        # --- goals: several named/colored targets with optional time ------
        self.target_field = ft.TextField(
            label="Дистанция, км",
            value="25",
            width=130,
            dense=True,
            keyboard_type=ft.KeyboardType.NUMBER,
            text_style=ft.TextStyle(color=C["text"], size=14),
            label_style=ft.TextStyle(color=C["muted"], size=11),
            border_color=C["border"],
            focused_border_color=C["accent"],
            cursor_color=C["accent"],
            border_radius=12,
            on_submit=self._on_target_field,
            on_blur=self._on_target_field,
        )
        self.target_slider = ft.Slider(
            min=1,
            max=200,
            divisions=199,
            value=25,
            label="{value} км",
            on_change_end=self._on_target_change,
            expand=True,
            active_color=C["accent"],
            thumb_color=C["accent"],
        )
        chips = ft.Row(
            spacing=6,
            wrap=True,
            controls=[
                ft.Chip(label=ft.Text("10"), on_click=lambda e, v=10: self._set_target(v)),
                ft.Chip(label=ft.Text("25"), on_click=lambda e, v=25: self._set_target(v)),
                ft.Chip(label=ft.Text("50"), on_click=lambda e, v=50: self._set_target(v)),
                ft.Chip(label=ft.Text("100"), on_click=lambda e, v=100: self._set_target(v)),
                ft.Chip(label=ft.Text("200"), on_click=lambda e, v=200: self._set_target(v)),
            ],
        )
        self.goals_editor = ft.Column(spacing=6)
        self.goals_add_btn = ft.OutlinedButton(
            "Добавить цель",
            icon=ft.Icons.ADD_CIRCLE_OUTLINE,
            on_click=self._on_goal_add,
        )
        target_card = _card(
            ft.Column(
                [
                    ft.Row(
                        [
                            self.target_field,
                            ft.FilledButton(
                                "Задать",
                                icon=ft.Icons.CHECK,
                                on_click=self._on_target_field,
                                style=ft.ButtonStyle(
                                    bgcolor=C["accent"],
                                    color=C["bg"],
                                    shape=ft.RoundedRectangleBorder(radius=12),
                                ),
                            ),
                        ],
                        spacing=8,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    self.target_slider,
                    chips,
                    ft.Text("Промежуточные цели (имя · дистанция · цвет · время)",
                            size=11, color=C["muted"]),
                    self.goals_editor,
                    self.goals_add_btn,
                ],
                spacing=8,
            )
        )

        # --- map / route ------------------------------------------------------
        self.map_switch = _switch("Карта во время езды", on_change=self._on_map_toggle)
        self.route_drop = ft.Dropdown(
            label="Маршрут (GPX)",
            width=220,
            options=[],
            on_select=self._on_route_pick,
        )
        self.route_import_btn = ft.OutlinedButton(
            "Загрузить GPX",
            icon=ft.Icons.UPLOAD_FILE,
            on_click=self._on_route_import,
        )
        self.route_clear_btn = ft.IconButton(
            ft.Icons.CLEAR,
            tooltip="Сбросить маршрут",
            on_click=self._on_route_clear,
        )
        self.nav_btn = ft.FilledButton(
            "Навигатор",
            icon=ft.Icons.NAVIGATION,
            tooltip="Карта с маршрутом",
            on_click=self._on_open_navigator,
            disabled=True,
            style=ft.ButtonStyle(
                bgcolor=C["accent"], color=C["bg"],
                shape=ft.RoundedRectangleBorder(radius=12),
            ),
        )
        self.online_btn = ft.FilledTonalButton(
            "Онлайн-маршрут",
            icon=ft.Icons.ROUTE,
            tooltip="Написать точки как в Google Maps — маршрут построится по сети",
            on_click=self._open_online_route_dialog,
        )
        self.map_note = ft.Text("Карта: выключена", size=12, color=C["muted"])
        map_card = _card(
            ft.Column(
                [
                    ft.Row(
                        [
                            self.map_switch,
                            self.route_drop,
                        ],
                        spacing=6,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    ft.Row(
                        [self.route_import_btn, self.route_clear_btn, self.nav_btn],
                        spacing=6,
                        wrap=True,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    ft.Row([self.online_btn], spacing=6),
                    self.map_note,
                ],
                spacing=6,
            )
        )

        # --- controls ---------------------------------------------------------
        self.btn_start = ft.FilledButton(
            "Старт",
            icon=ft.Icons.PLAY_ARROW,
            on_click=self._on_start,
            style=ft.ButtonStyle(shape=ft.RoundedRectangleBorder(radius=12)),
        )
        self.btn_pause = ft.Button(
            "Пауза",
            icon=ft.Icons.PAUSE,
            on_click=self._on_pause,
            disabled=True,
        )
        self.btn_finish = ft.Button(
            "Финиш",
            icon=ft.Icons.FLAG,
            on_click=self._on_finish,
            disabled=True,
        )
        self.train_status = ft.Text("", size=12, color=C["muted"])

        # --- live map during training ------------------------------------
        self.train_map_img = ft.Image(
            src="", visible=False, fit=ft.BoxFit.CONTAIN, width=340, height=220
        )
        self.train_map_note = ft.Text("Карта во время тренировки", size=11, color=C["muted"])
        # линия снизу карты: сколько километров осталось до финиша
        self.train_map_left_txt = ft.Text("Осталось — км", size=11, color=C["text"])
        self.train_map_prog = ft.ProgressBar(
            value=0.0, color=C["route"], bgcolor="#C9CDD3", height=6, border_radius=3,
        )
        self.train_map_footer = ft.Container(
            visible=False,
            width=340,
            content=ft.Column(
                [
                    ft.Row(
                        [
                            ft.Text("До финиша", size=11, color=C["muted"]),
                            ft.Container(expand=True),
                            self.train_map_left_txt,
                        ],
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    self.train_map_prog,
                ],
                spacing=3,
            ),
        )

        # --- navigator map (Yandex-style full-screen route view) ---------
        self.route_map_img = ft.Image(
            src="", visible=False, fit=ft.BoxFit.FILL, expand=True
        )

        # --- pinned ghost bar at the bottom of the screen ----------------
        self.ghost_bar_txt = ft.Text("—", size=14, weight=ft.FontWeight.BOLD, color=C["muted"])
        self.ghost_bar = ft.Container(
            visible=False,
            bgcolor=ft.Colors.with_opacity(0.92, C["card"]),
            border_radius=10,
            padding=ft.padding.Padding.symmetric(vertical=8, horizontal=12),
            content=ft.Row(
                [ft.Icon(ft.Icons.FLASH_ON, size=16, color=C["muted"]),
                 self.ghost_bar_txt],
                spacing=6,
                alignment=ft.MainAxisAlignment.CENTER,
            ),
        )

        # --- goal progress card (line + next goal label) ------------------
        goal_progress_card = _card(
            ft.Column(
                [
                    ft.Row(
                        [
                            ft.Text("Прогресс", size=12, color=C["muted"]),
                            ft.Container(expand=True),
                            self.ring_pct,
                        ],
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    self.goal_next_txt,
                    self.goal_line,
                    self.ring_dist,
                    self.goal_chips,
                ],
                spacing=4,
                horizontal_alignment=ft.CrossAxisAlignment.CENTER,
            )
        )

        content_col = ft.Column(
            [
                goal_progress_card,
                ft.Row(
                    [self.speed_txt, ft.Text("км/ч", size=22, color=C["muted"])],
                    alignment=ft.MainAxisAlignment.CENTER,
                    spacing=6,
                ),
                row1,
                row2,
                row3,
                row3b,
                row4,
                gps_card,
                rival_card,
                target_card,
                map_card,
                ft.Row(
                    [self.btn_start, self.btn_pause, self.btn_finish],
                    spacing=8,
                    alignment=ft.MainAxisAlignment.CENTER,
                ),
                ft.Container(content=self.train_status, alignment=ft.Alignment(0, 0)),
                ft.Row(
                    [self.train_map_img],
                    alignment=ft.MainAxisAlignment.CENTER,
                ),
                self.train_map_footer,
                self.train_map_note,
            ],
            spacing=12,
            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
            scroll=ft.ScrollMode.AUTO,
        )

        self.train_view = ft.Container(
            expand=True,
            visible=True,
            padding=0,
            content=ft.Stack(
                [
                    ft.Container(content=content_col, padding=8, expand=True),
                    ft.Container(
                        content=self.ghost_bar,
                        visible=False,
                        alignment=ft.Alignment(0, 1),
                        padding=ft.padding.Padding.symmetric(horizontal=8, vertical=6),
                    ),
                ],
                expand=True,
            ),
        )

        return ft.Container(
            expand=True,
            visible=True,
            padding=0,
            content=ft.Stack(
                [
                    self.train_view,
                    self._build_route_view(),
                    self._build_summary_view(),
                ],
                expand=True,
            ),
        )

    # ------------------------------------------------------- navigator view

    def _build_route_view(self) -> ft.Container:
        """Полноэкранная карта маршрута в духе Яндекс Карт."""
        self.route_title_txt = ft.Text(
            "Маршрут", size=15, weight=ft.FontWeight.BOLD, color=C["text"], expand=True
        )
        self.route_badge = ft.Container(
            bgcolor=ft.Colors.with_opacity(0.14, C["accent"]),
            border_radius=8,
            padding=ft.padding.Padding.symmetric(vertical=3, horizontal=8),
            content=ft.Text(
                "НАВИГАТОР", size=10, weight=ft.FontWeight.BOLD, color=C["accent"]
            ),
        )
        self.route_speed_txt = ft.Text(
            "0.0", size=64, weight=ft.FontWeight.BOLD, color=C["text"]
        )
        self.route_avg_txt = ft.Text(
            "0.0", size=18, weight=ft.FontWeight.BOLD, color=C["text"]
        )
        self.route_time_txt = ft.Text(
            "0:00", size=18, weight=ft.FontWeight.BOLD, color=C["text"]
        )
        self.route_dist_txt = ft.Text(
            "0.00", size=18, weight=ft.FontWeight.BOLD, color=C["text"]
        )
        self.route_left_txt = ft.Text(
            "--", size=18, weight=ft.FontWeight.BOLD, color=C["blue"]
        )
        self.route_ele_txt = ft.Text(
            "0", size=18, weight=ft.FontWeight.BOLD, color=C["text"]
        )
        self.route_ghost_txt = ft.Text("", size=12, color=C["muted"], visible=False)
        self.route_progress = ft.ProgressBar(
            value=0.0, color=C["blue"], bgcolor=C["border"], height=8,
            border_radius=4,
        )
        self.route_note = ft.Text(
            "Загрузите GPX-маршрут и нажмите «Поехали»", size=11, color=C["muted"]
        )

        def route_metric(label: str, value_txt: ft.Text, unit: str = "") -> ft.Column:
            return ft.Column(
                [
                    ft.Text(label, size=10, color=C["muted"]),
                    ft.Row(
                        [
                            value_txt,
                            ft.Text(unit, size=10, color=C["muted"]) if unit else ft.Text(""),
                        ],
                        spacing=2,
                        vertical_alignment=ft.CrossAxisAlignment.END,
                    ),
                ],
                spacing=0,
            )

        bottom_card = ft.Container(
            bgcolor=ft.Colors.with_opacity(0.95, C["card"]),
            border_radius=16,
            padding=ft.padding.Padding.symmetric(vertical=10, horizontal=14),
            content=ft.Column(
                [
                    ft.Row(
                        [
                            ft.Row(
                                [
                                    self.route_speed_txt,
                                    ft.Text("км/ч", size=14, color=C["muted"]),
                                ],
                                spacing=4,
                                vertical_alignment=ft.CrossAxisAlignment.END,
                            ),
                            ft.Container(expand=True),
                            route_metric("Средняя", self.route_avg_txt, "км/ч"),
                            route_metric("Время", self.route_time_txt),
                        ],
                        vertical_alignment=ft.CrossAxisAlignment.END,
                        spacing=10,
                    ),
                    self.route_ghost_txt,
                    ft.Row(
                        [
                            self.route_note,
                            ft.Container(expand=True),
                            route_metric("Дистанция", self.route_dist_txt, "км"),
                            route_metric("Высота", self.route_ele_txt, "м"),
                        ],
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        spacing=10,
                    ),
                ],
                spacing=6,
            ),
        )

        # линия снизу навигатора: сколько километров осталось до финиша
        route_bottom_line = ft.Container(
            bgcolor=ft.Colors.with_opacity(0.96, C["card"]),
            border_radius=12,
            padding=ft.padding.Padding.symmetric(vertical=7, horizontal=12),
            content=ft.Column(
                [
                    ft.Row(
                        [
                            ft.Icon(ft.Icons.FLAG, size=14, color=C["accent"]),
                            ft.Text("Осталось", size=11, color=C["muted"]),
                            ft.Container(expand=True),
                            self.route_left_txt,
                            ft.Text("км", size=11, color=C["muted"]),
                        ],
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    self.route_progress,
                ],
                spacing=5,
                tight=True,
            ),
        )

        self.route_view = ft.Container(
            expand=True,
            visible=False,
            bgcolor=MAP["bg"],
            padding=ft.padding.Padding(top=26, right=8, bottom=8, left=8),
            content=ft.Column(
                [
                    ft.Row(
                        [
                            ft.IconButton(
                                ft.Icons.ARROW_BACK,
                                tooltip="Закрыть навигатор",
                                on_click=self._close_route_view,
                            ),
                            self.route_title_txt,
                            ft.IconButton(
                                ft.Icons.ZOOM_OUT,
                                tooltip="Отдалить",
                                icon_size=20,
                                on_click=self._nav_zoom_out,
                            ),
                            ft.IconButton(
                                ft.Icons.ZOOM_IN,
                                tooltip="Приблизить",
                                icon_size=20,
                                on_click=self._nav_zoom_in,
                            ),
                            ft.IconButton(
                                ft.Icons.FIT_SCREEN,
                                tooltip="Весь маршрут",
                                icon_size=20,
                                on_click=self._nav_zoom_fit,
                            ),
                            self.route_badge,
                        ],
                        spacing=2,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    ft.Container(
                        expand=True,
                        content=ft.Stack(
                            [
                                ft.Container(
                                    content=ft.InteractiveViewer(
                                        content=ft.Container(
                                            content=self.route_map_img,
                                            expand=True,
                                        ),
                                        pan_enabled=True,
                                        scale_enabled=True,
                                        min_scale=1.0,
                                        max_scale=10.0,
                                        expand=True,
                                    ),
                                    expand=True,
                                    alignment=ft.Alignment(0, 0),
                                ),
                                ft.Container(
                                    content=bottom_card,
                                    alignment=ft.Alignment(-1, 1),
                                    padding=ft.padding.Padding(left=4, right=4, bottom=4, top=4),
                                ),
                            ],
                            expand=True,
                        ),
                    ),
                    route_bottom_line,
                ],
                spacing=8,
            ),
        )
        return self.route_view

    def _open_route_view(self) -> None:
        if not self._route_points:
            self._snack("Сначала загрузите GPX-маршрут")
            return
        self.route_view.visible = True
        self.route_title_txt.value = self._route_name or "Маршрут"
        self.page.update()
        self._kick_live_fix()
        self.page.run_task(self._render_train_map)

    def _on_open_navigator(self, e) -> None:
        self._open_route_view()

    def _close_route_view(self, e) -> None:
        self.route_view.visible = False
        self.page.update()

    def _nav_set_zoom(self, factor: float) -> None:
        self._nav_zoom = max(0.08, min(2.0, self._nav_zoom * factor))
        self._request_map_render()

    def _nav_zoom_in(self, e) -> None:
        self._nav_set_zoom(0.7)

    def _nav_zoom_out(self, e) -> None:
        self._nav_set_zoom(1.0 / 0.7)

    def _nav_zoom_fit(self, e) -> None:
        self._nav_zoom = 1.0
        self._request_map_render()

    # ------------------------------------------------------ summary view

    def _build_summary_view(self) -> ft.Container:
        self.summary_view = ft.Container(
            expand=True,
            visible=False,
            padding=8,
        )
        self.su_dist = ft.Text("0.00", size=22, weight=ft.FontWeight.BOLD, color=C["text"])
        self.su_time = ft.Text("0:00", size=22, weight=ft.FontWeight.BOLD, color=C["text"])
        self.su_avg = ft.Text("0.0", size=22, weight=ft.FontWeight.BOLD, color=C["text"])
        self.su_max = ft.Text("0.0", size=22, weight=ft.FontWeight.BOLD, color=C["text"])
        self.su_ascent = ft.Text("0", size=22, weight=ft.FontWeight.BOLD, color=C["text"])
        self.su_moving = ft.Text("0:00", size=22, weight=ft.FontWeight.BOLD, color=C["text"])
        self.su_coast = ft.Text("0%", size=22, weight=ft.FontWeight.BOLD, color=C["text"])
        self.su_suffer = ft.Text("0", size=22, weight=ft.FontWeight.BOLD, color=C["text"])
        self.su_power = ft.Text("0", size=22, weight=ft.FontWeight.BOLD, color=C["text"])
        self.su_np = ft.Text("0", size=22, weight=ft.FontWeight.BOLD, color=C["text"])
        self.su_max_power = ft.Text("0", size=22, weight=ft.FontWeight.BOLD, color=C["text"])
        self.su_rec1 = ft.Text("--", size=20, weight=ft.FontWeight.BOLD, color=C["text"])
        self.su_rec5 = ft.Text("--", size=20, weight=ft.FontWeight.BOLD, color=C["text"])
        self.su_rec10 = ft.Text("--", size=20, weight=ft.FontWeight.BOLD, color=C["text"])
        self.su_rec_custom = ft.Text(
            "--", size=20, weight=ft.FontWeight.BOLD, color=C["accent"]
        )
        self.su_rec_note = ft.Text("", size=10, color=C["muted"])
        self.su_kcal = ft.Text("0", size=22, weight=ft.FontWeight.BOLD, color=C["accent"])
        self.su_loss = ft.Text("0", size=22, weight=ft.FontWeight.BOLD, color=C["text"])
        self.su_hr = ft.Text("--", size=22, weight=ft.FontWeight.BOLD, color=C["muted"])

        stats1 = ft.Row(
            spacing=6,
            controls=[
                _metric("Дистанция, км", self.su_dist),
                _metric("Время", self.su_time),
                _metric("Средняя", self.su_avg, unit="км/ч"),
                _metric("Макс.", self.su_max, unit="км/ч"),
            ],
        )
        stats2 = ft.Row(
            spacing=6,
            controls=[
                _metric("Высота +", self.su_ascent, unit="м"),
                _metric("Высота −", self.su_loss, unit="м"),
                _metric("В движении", self.su_moving),
                _metric("Свободный ход", self.su_coast),
            ],
        )
        stats3 = ft.Row(
            spacing=6,
            controls=[
                _metric("Калории", self.su_kcal, unit="ккал"),
                _metric("Пульс", self.su_hr, unit="уд/мин"),
                _metric("Suffer Score", self.su_suffer),
            ],
        )
        stats4 = ft.Row(
            spacing=6,
            controls=[
                _metric("Ср. мощность", self.su_power, unit="Вт"),
                _metric("NP", self.su_np, unit="Вт"),
                _metric("Макс. мощн.", self.su_max_power, unit="Вт"),
            ],
        )
        stats5 = ft.Row(
            spacing=6,
            controls=[
                _metric("Рекорд 1 км", self.su_rec1, unit="км/ч"),
                _metric("Рекорд 5 км", self.su_rec5, unit="км/ч"),
                _metric("Рекорд 10 км", self.su_rec10, unit="км/ч"),
            ],
        )
        stats5b = ft.Row(
            spacing=6,
            controls=[
                _metric(
                    "Свой рекорд",
                    ft.Column(
                        [self.su_rec_custom, self.su_rec_note],
                        spacing=0,
                        horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    unit="км/ч",
                ),
            ],
        )

        self.summary_climbs = ft.Column(spacing=6)
        self.summary_zones = ft.Column(spacing=4)
        self._su_ele_note = ft.Text("", size=12, color=C["muted"])

        self.su_speed_img = ft.Image(src="", visible=False)
        self.su_ele_img = ft.Image(src="", visible=False)
        self.su_grade_img = ft.Image(src="", visible=False)
        self.su_power_img = ft.Image(src="", visible=False)
        self.su_kcal_img = ft.Image(src="", visible=False)
        self.su_map_img = ft.Image(src="", visible=False)

        self.btn_save_gpx = ft.FilledButton(
            "Скачать GPX",
            icon=ft.Icons.FILE_DOWNLOAD,
            on_click=self._on_save_gpx,
            style=ft.ButtonStyle(shape=ft.RoundedRectangleBorder(radius=12)),
        )
        self.btn_save_json = ft.FilledButton(
            "Скачать JSON",
            icon=ft.Icons.DESCRIPTION,
            on_click=self._on_save_json,
            style=ft.ButtonStyle(shape=ft.RoundedRectangleBorder(radius=12)),
        )
        self.btn_share = ft.Button(
            "Поделиться",
            icon=ft.Icons.SHARE,
            on_click=self._on_share,
        )
        self.btn_delete_ride = ft.Button(
            "Удалить поездку",
            icon=ft.Icons.DELETE_OUTLINE,
            on_click=self._on_delete_last_ride,
            style=ft.ButtonStyle(color=C["accent"]),
        )

        self.summary_view.content = ft.Column(
            [
                ft.Row(
                    [
                        ft.Text("Итоги заезда", size=18, weight=ft.FontWeight.BOLD, color=C["text"], expand=True),
                        ft.IconButton(ft.Icons.CLOSE, tooltip="Закрыть", on_click=self._close_summary),
                    ]
                ),
                stats1,
                stats2,
                self._su_ele_note,
                stats3,
                stats4,
                stats5,
                stats5b,
                ft.Text("Подъёмы", size=14, weight=ft.FontWeight.BOLD, color=C["text"]),
                self.summary_climbs,
                ft.Text("Зоны скорости", size=14, weight=ft.FontWeight.BOLD, color=C["text"]),
                self.summary_zones,
                self.su_speed_img,
                self.su_ele_img,
                self.su_grade_img,
                self.su_power_img,
                self.su_kcal_img,
                self.su_map_img,
                ft.Row(
                    [self.btn_save_gpx, self.btn_save_json, self.btn_share],
                    spacing=8,
                    alignment=ft.MainAxisAlignment.CENTER,
                    wrap=True,
                ),
                ft.Row(
                    [self.btn_delete_ride],
                    alignment=ft.MainAxisAlignment.CENTER,
                ),
            ],
            spacing=12,
            scroll=ft.ScrollMode.AUTO,
        )
        return self.summary_view

    def _close_summary(self, e) -> None:
        self.summary_view.visible = False
        self.train_view.visible = True
        self.page.update()

    def _on_delete_last_ride(self, e) -> None:
        if self._saved_id:
            db.RideDatabase.delete_ride(self._saved_id)
            self._saved_id = 0
            self._refresh_history()
            self._refresh_ghost_options()
            self._snack("Поездка удалена из истории")
            self._close_summary(None)
        else:
            self._snack("Нечего удалять")

    def _fill_summary(self, ride, report: dict) -> None:
        st = report
        self.su_dist.value = f"{st['distance_m'] / 1000.0:.2f}"
        self.su_time.value = fmt_dur(st["duration_s"])
        self.su_avg.value = f"{st['avg_speed_kph']:.1f}"
        self.su_max.value = f"{st['max_speed_kph']:.1f}"
        self.su_ascent.value = f"{st['elevation_gain_m']:.0f}"
        self.su_loss.value = f"{st.get('elevation_loss_m', 0.0):.0f}"
        self.su_kcal.value = f"{st.get('kcal', 0.0):.0f}"
        self.su_moving.value = fmt_dur(st["moving_s"])
        for t in (self.su_time, self.su_moving):
            t.size = 17 if str(t.value).count(":") >= 2 else 22
        self._su_ele_note.value = (
            f"Высота от старта: {st.get('elev_delta_m', 0.0):+.0f} м · "
            f"спуск: {st.get('elevation_loss_m', 0.0):.0f} м"
        )
        self.su_coast.value = f"{st['coasting_percent_of_moving']:.0f}%"
        self.su_suffer.value = f"{st['suffer_score']:.0f}"
        self.su_power.value = f"{st.get('avg_power_w', 0.0):.0f}"
        self.su_np.value = f"{st.get('np_w', 0.0):.0f}"
        self.su_max_power.value = f"{st.get('max_power_w', 0.0):.0f}"
        recs = st.get("records", {})
        self.su_rec1.value = (
            f"{recs[1000]['speed_kph']:.1f}" if recs.get(1000, {}).get("speed_kph") else "--"
        )
        self.su_rec5.value = (
            f"{recs[5000]['speed_kph']:.1f}" if recs.get(5000, {}).get("speed_kph") else "--"
        )
        self.su_rec10.value = (
            f"{recs[10000]['speed_kph']:.1f}" if recs.get(10000, {}).get("speed_kph") else "--"
        )
        custom = recs.get(self._record_km * 1000.0, {})
        if custom.get("speed_kph"):
            self.su_rec_custom.value = f"{custom['speed_kph']:.1f}"
            self.su_rec_note.value = (
                f"лучшие {self._record_km:g} км: с "
                f"{custom['start_m'] / 1000.0:.2f} по "
                f"{custom['end_m'] / 1000.0:.2f} км"
            )
        else:
            self.su_rec_custom.value = "--"
            self.su_rec_note.value = f"отрезок {self._record_km:g} км не набран"

        self.summary_climbs.controls.clear()
        if not st["climbs"]:
            self.summary_climbs.controls.append(
                ft.Text("Подъёмов длиннее 1 км не найдено", size=12, color=C["muted"], italic=True)
            )
        for cl in st["climbs"]:
            self.summary_climbs.controls.append(
                ft.Container(
                    bgcolor=C["card"],
                    border_radius=10,
                    padding=10,
                    content=ft.Row(
                        [
                            ft.Container(
                                bgcolor=C["yellow"] if cl["category"] == "HC" else C["blue"],
                                border_radius=8,
                                padding=ft.padding.Padding.symmetric(vertical=4, horizontal=8),
                                content=ft.Text(
                                    cl["category"], size=11, weight=ft.FontWeight.BOLD, color="#000000"
                                ),
                            ),
                            ft.Text(
                                f"{cl['length_m'] / 1000.0:.1f} км · +{cl['gain_m']:.0f} м · "
                                f"{cl['avg_gradient_pct']:.1f}%",
                                size=13,
                                color=C["text"],
                            ),
                        ],
                        spacing=8,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                )
            )

        self.summary_zones.controls.clear()
        moving = st["moving_s"] or 1.0
        for name, secs in st["speed_zones_s"].items():
            pct = secs / moving * 100.0
            self.summary_zones.controls.append(
                ft.Row(
                    [
                        ft.Text(name, size=12, color=C["muted"], width=56),
                        ft.ProgressBar(value=min(1.0, pct / 60.0), height=8, color=C["blue"], bgcolor=C["card"]),
                        ft.Text(f"{secs / 60.0:.1f} мин ({pct:.0f}%)", size=12, color=C["text"], width=130),
                    ],
                    spacing=8,
                )
            )
        self.summary_zones.controls.append(
            ft.Text(
                "Suffer Score — оценка нагрузки без датчика пульса (по скорости и рельефу)",
                size=10, color=C["muted"], italic=True,
            )
        )

    # ------------------------------------------------------ ride controls

    def _set_target(self, v: float) -> None:
        v = max(0.1, min(100000.0, float(v)))
        self.target_km = v
        if v > self.target_slider.max:
            self.target_slider.max = float(int(v) + 1)
            self.target_slider.divisions = max(199, int(self.target_slider.max) - 1)
        self.target_slider.value = self.target_km
        self.target_field.value = f"{self.target_km:g}"
        self.ring_dist.value = f"0.00 / {self.target_km:g} км"
        self._refresh_goal_line()
        self.page.update()

    def _on_target_change(self, e) -> None:
        self._set_target(float(e.control.value))

    def _on_target_field(self, e=None) -> None:
        """Своя цель: любое число км из поля ввода."""
        raw = (self.target_field.value or "").replace(",", ".").strip()
        try:
            v = float(raw)
        except ValueError:
            self._snack("Введите число, например 42.5")
            self.target_field.value = f"{self.target_km:g}"
            self.page.update()
            return
        if v <= 0.0:
            self._snack("Дистанция должна быть больше 0")
            self.target_field.value = f"{self.target_km:g}"
            self.page.update()
            return
        self._set_target(v)

    def _on_record_set(self, e=None) -> None:
        """Свой рекорд: выбираем длину отрезка в км."""
        raw = (self.record_field.value or "").replace(",", ".").strip()
        try:
            km = float(raw)
        except ValueError:
            self._snack("Рекорд: введите длину в км, например 3")
            return
        if km < 0.1 or km > 200.0:
            self._snack("Рекорд: длина 0.1–200 км")
            return
        self._record_km = km
        self.rec_custom_note.value = f"отрезок {km:g} км: ищем..."
        if self.recording:
            self.session.set_record_distance(km)
        self._snack(f"Свой рекорд: лучшие {km:g} км")
        self.page.update()

    # ------------------------------------------------------------ goals

    GOAL_COLORS = (
        ("#FF2D55", "Красный"),
        ("#4DA6FF", "Синий"),
        ("#3FB950", "Зелёный"),
        ("#E3B341", "Жёлтый"),
        ("#F0883E", "Оранжевый"),
        ("#C678DD", "Фиолетовый"),
        ("#56D4DD", "Бирюзовый"),
        ("#FFFFFF", "Белый"),
    )

    def _on_goal_add(self, e) -> None:
        self._goal_seq += 1
        self.goals.append({
            "id": self._goal_seq,
            "name": f"Цель {len(self.goals) + 1}",
            "dist_km": 10.0,
            "color": self.GOAL_COLORS[len(self.goals) % len(self.GOAL_COLORS)][0],
            "time_s": None,
        })
        self._rebuild_goals_editor()
        self._refresh_goal_line()

    def _rebuild_goals_editor(self) -> None:
        self.goals_editor.controls.clear()
        for g in self.goals:
            name_f = ft.TextField(
                value=g["name"], dense=True, width=110,
                label="Имя", on_change=lambda e, gid=g["id"]: self._goal_field(gid, "name", e.control.value),
            )
            dist_f = ft.TextField(
                value=f"{g['dist_km']:.1f}", dense=True, width=76,
                label="км", keyboard_type=ft.KeyboardType.NUMBER,
                on_change=lambda e, gid=g["id"]: self._goal_field(gid, "dist_km", e.control.value),
            )
            time_f = ft.TextField(
                value="", dense=True, width=96,
                label="Время м:с", keyboard_type=ft.KeyboardType.NUMBER,
                hint_text="—",
                on_change=lambda e, gid=g["id"]: self._goal_field(gid, "time_s", e.control.value),
            )
            color_btns = ft.Row(spacing=2)
            for hexc, _ in self.GOAL_COLORS:
                color_btns.controls.append(
                    ft.Container(
                        width=16, height=16,
                        bgcolor=hexc,
                        border_radius=8,
                        ink=True,
                        on_click=lambda e, gid=g["id"], c=hexc: self._goal_color(gid, c),
                        tooltip=hexc,
                    )
                )
            row = ft.Row(
                [name_f, dist_f, time_f, color_btns,
                 ft.IconButton(ft.Icons.DELETE_OUTLINE, icon_size=18,
                               on_click=lambda e, gid=g["id"]: self._on_goal_remove(gid))],
                spacing=4,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            )
            self.goals_editor.controls.append(row)
        if not self.goals:
            self.goals_editor.controls.append(
                ft.Text("Нет промежуточных целей — добавьте", size=11, color=C["muted"], italic=True)
            )
        self.page.update()

    def _goal_field(self, gid: int, key: str, val: str) -> None:
        for g in self.goals:
            if g["id"] == gid:
                if key == "dist_km":
                    try:
                        g["dist_km"] = max(0.1, float(val or "0"))
                    except ValueError:
                        pass
                elif key == "time_s":
                    v = (val or "").strip()
                    if not v:
                        g["time_s"] = None
                    else:
                        parts = v.replace(",", ":").split(":")
                        try:
                            nums = [int(p) for p in parts]
                            g["time_s"] = nums[0] * 60 + (nums[1] if len(nums) > 1 else 0)
                        except ValueError:
                            pass
                else:
                    g["name"] = val or g["name"]
        self._refresh_goal_line()

    def _goal_color(self, gid: int, color: str) -> None:
        for g in self.goals:
            if g["id"] == gid:
                g["color"] = color
        self._refresh_goal_line()

    def _on_goal_remove(self, gid: int) -> None:
        self.goals = [g for g in self.goals if g["id"] != gid]
        self._rebuild_goals_editor()
        self._refresh_goal_line()

    def _next_goal(self, dist_m: float) -> dict | None:
        for g in sorted(self.goals, key=lambda x: x["dist_km"]):
            if g["dist_km"] * 1000.0 > dist_m + 1.0:
                return g
        return None

    def _goal_line_end_m(self) -> float:
        if self.goals:
            return max(g["dist_km"] * 1000.0 for g in self.goals)
        return max(1.0, self.target_km * 1000.0)

    def _refresh_goal_line(self) -> None:
        st = self.session.state()
        dist_m = st["distance_m"]
        end_m = self._goal_line_end_m()
        pct = min(100.0, dist_m / end_m * 100.0)
        nxt = self._next_goal(dist_m)
        color = nxt["color"] if nxt else C["accent"]
        self.goal_line.controls.clear()
        pf = max(1, min(99, int(round(pct))))
        self.goal_line.controls.append(
            ft.Container(bgcolor=color, border_radius=5, expand=pf)
        )
        self.goal_line.controls.append(
            ft.Container(bgcolor=C["card"], border_radius=5, expand=100 - pf)
        )
        if nxt:
            left_m = nxt["dist_km"] * 1000.0 - dist_m
            txt = f"→ {nxt['name']} · {nxt['dist_km']:.1f} км"
            if nxt["time_s"]:
                gap = self._goal_time_gap(nxt)
                if gap is None:
                    txt += f" · {fmt_dur(nxt['time_s'])}"
                elif gap <= 0:
                    txt += f" · нагоняем {fmt_gap(gap)}"
                else:
                    txt += f" · отстаём {fmt_gap(gap)}"
            else:
                txt += f" · осталось {left_m / 1000.0:.1f} км"
            self.goal_next_txt.value = txt
            self.goal_next_txt.color = nxt["color"]
        else:
            self.goal_next_txt.value = "Все цели достигнуты"
            self.goal_next_txt.color = C["green"]
        chips = []
        for g in sorted(self.goals, key=lambda x: x["dist_km"]):
            done = dist_m >= g["dist_km"] * 1000.0
            chips.append(
                ft.Container(
                    bgcolor=ft.Colors.with_opacity(0.15, g["color"]),
                    border_radius=8,
                    padding=ft.padding.Padding.symmetric(vertical=2, horizontal=8),
                    content=ft.Row(
                        [ft.Icon(ft.Icons.CHECK_CIRCLE if done else ft.Icons.CIRCLE_OUTLINED,
                                 size=12, color=g["color"]),
                         ft.Text(g["name"], size=10,
                                 color=g["color"] if not done else C["muted"])],
                        spacing=4,
                    ),
                )
            )
        self.goal_chips.controls = chips

    def _goal_time_gap(self, goal: dict) -> float | None:
        """Gap vs the goal's target time, linear pacing assumption."""
        if not goal["time_s"]:
            return None
        st = self.session.state()
        dist_m = st["distance_m"]
        goal_m = goal["dist_km"] * 1000.0
        if dist_m <= 10.0:
            return None
        expected_s = dist_m / goal_m * goal["time_s"]
        return st["elapsed_s"] - expected_s

    async def _on_gps_toggle(self, e) -> None:
        want = bool(e.control.value)
        if not want:
            self.gps_mode = False
            self.gps_status.value = "GPS: выключен"
            self.page.update()
            return
        if not self.gps.available:
            e.control.value = False
            self.gps_mode = False
            self.gps_status.value = "GPS недоступен"
            self.page.update()
            return
        if not self.gps.permission_ok:
            self.gps_status.value = "GPS: запрашиваю разрешение..."
            self.page.update()
            ok = await self.gps.request_permission(want_background=True)
            if not ok:
                self.gps_status.value = (
                    "GPS: нужно разрешение «Разрешить всегда» (или «Только при использовании») "
                    "для фоновой записи"
                )
                self.page.update()
                return
        self.gps_mode = True
        self.gps_status.value = "GPS: готов"
        self.page.update()

    # -------------------------------------------------- призраки (соперники)

    def _on_ghost_mode_change(self, e) -> None:
        custom = e.control.value == "custom"
        self.ghost_pick_btn.visible = not custom
        self.ghost_add_custom_btn.visible = custom
        self.ghost_speed_field.visible = custom
        self.ghost_dist_field.visible = custom
        self.ghost_fields_hint.visible = custom
        self.ghost_gap_txt.value = self._ghosts_status_text()
        self.page.update()

    def _ghosts_status_text(self) -> str:
        if not self._ghost_rides:
            return (
                "Соперников нет: «Из истории» или добавьте ручного "
                "(длина + средняя скорость)"
            )
        names = ", ".join(g["name"] for g in self._ghost_rides[:3])
        more = (
            f" и ещё {len(self._ghost_rides) - 3}"
            if len(self._ghost_rides) > 3
            else ""
        )
        return f"{len(self._ghost_rides)} соперник(а): {names}{more}"

    def _load_session_ghosts(self) -> None:
        """Перенести всех выбранных соперников в текущую сессию."""
        self.session.clear_ghost()
        for g in self._ghost_rides:
            self.session.add_ghost(g["points"], g["name"])

    def _on_add_custom_ghost(self, e) -> None:
        """Ручной призрак: задаём длину заезда и среднюю скорость сами."""
        try:
            speed = float((self.ghost_speed_field.value or "25").replace(",", "."))
            dist_raw = (self.ghost_dist_field.value or "").strip().replace(",", ".")
            dist_km = float(dist_raw or "0") if dist_raw else 0.0
        except ValueError:
            self._snack("Призрак: введите числа (км и км/ч)")
            return
        if speed < 5 or speed > 80:
            self._snack("Призрак: средняя скорость 5-80 км/ч")
            return
        if dist_raw and (dist_km < 0.5 or dist_km > 2000):
            self._snack("Призрак: длина заезда 0.5-2000 км")
            return
        points = self._create_custom_ghost(speed, dist_km * 1000)
        self._ghost_seq -= 1
        name = (
            f"Ручной {speed:.0f} км/ч · {dist_km:.0f} км"
            if dist_km > 0
            else f"Ручной {speed:.0f} км/ч · без лимита"
        )
        self._ghost_rides.append(
            {
                "id": self._ghost_seq,
                "name": name,
                "points": points,
                "color": self.GHOST_COLORS[
                    len(self._ghost_rides) % len(self.GHOST_COLORS)
                ],
            }
        )
        self._refresh_ghost_chips()
        self.ghost_gap_txt.value = self._ghosts_status_text()
        if self.recording and self.ghost_switch.value:
            self._load_session_ghosts()
        self.page.update()

    def _on_ghost_toggle(self, e) -> None:
        if not e.control.value:
            self.ghost_gap_txt.value = "Призраки выключены"
            self.race_txt.value = "Гонка не начата"
            self.race_txt.color = C["muted"]
            self.ghost_bar.visible = False
            self.ghost_list_txt.value = ""
            if self.recording:
                self.session.clear_ghost()
            self.page.update()
            return

        if not self._ghost_rides:
            e.control.value = False
            self.ghost_gap_txt.value = (
                "Соперников нет: «Из истории» или добавьте ручного "
                "(длина + средняя скорость)"
            )
            self.page.update()
            return
        self._load_session_ghosts()
        self.ghost_gap_txt.value = self._ghosts_status_text()
        self.page.update()

    # ------------------------------------------------- ghost picker (поиск)

    def _open_ghost_picker(self, e=None) -> None:
        """Модальный список тренировок с поиском и мультивыбором."""
        self._ghost_pick_metas = db.RideDatabase.list_rides()
        self._ghost_pick_sel = {g["id"] for g in self._ghost_rides}
        self.ghost_picker_search = ft.TextField(
            hint_text="Поиск: название, дата, км",
            prefix_icon=ft.Icons.SEARCH,
            dense=True,
            text_style=ft.TextStyle(color=C["text"], size=13),
            hint_style=ft.TextStyle(color=C["muted"], size=12),
            border_color=C["border"],
            focused_border_color=C["accent"],
            cursor_color=C["accent"],
            border_radius=12,
            on_change=self._filter_ghost_picker,
        )
        self.ghost_picker_list = ft.ListView(spacing=4, expand=True)
        self._fill_ghost_picker(self._ghost_pick_metas)
        if not self._ghost_pick_metas:
            self.ghost_picker_list.controls.append(
                ft.Text("Пока нет поездок — запишите тренировку", color=C["muted"], size=12)
            )
        dialog = ft.AlertDialog(
            modal=True,
            bgcolor=C["card"],
            title=ft.Text(
                "Соперники", size=16, weight=ft.FontWeight.BOLD, color=C["text"]
            ),
            content=ft.Container(
                width=320,
                height=390,
                content=ft.Column(
                    [self.ghost_picker_search, self.ghost_picker_list],
                    spacing=8,
                    expand=True,
                ),
            ),
            actions=[
                ft.TextButton(
                    "Закрыть", on_click=lambda e: self.page.pop_dialog()
                ),
                ft.FilledButton(
                    "Добавить",
                    on_click=self._apply_ghost_pick,
                    style=ft.ButtonStyle(bgcolor=C["accent"], color=C["bg"]),
                ),
            ],
        )
        self.page.show_dialog(dialog)

    def _fill_ghost_picker(self, metas) -> None:
        self.ghost_picker_list.controls.clear()
        if not metas:
            self.ghost_picker_list.controls.append(
                ft.Text("Ничего не найдено", color=C["muted"], size=12)
            )
            return
        for m in metas:
            selected = m["id"] in self._ghost_pick_sel
            dist = (m["distance_m"] or 0.0) / 1000.0
            date = (m["started_at"] or m["created_at"] or "")[:16]
            self.ghost_picker_list.controls.append(
                ft.Container(
                    bgcolor=(
                        ft.Colors.with_opacity(0.18, C["accent"])
                        if selected
                        else C["card2"]
                    ),
                    border=ft.Border.all(1, ft.Colors.with_opacity(0.08, "#FFFFFF")),
                    border_radius=14,
                    padding=10,
                    ink=True,
                    on_click=lambda e, mid=m["id"]: self._toggle_ghost_pick(mid),
                    content=ft.Row(
                        [
                            ft.Icon(
                                ft.Icons.CHECK_CIRCLE
                                if selected
                                else ft.Icons.CIRCLE_OUTLINED,
                                color=C["accent"] if selected else C["muted"],
                                size=20,
                            ),
                            ft.Column(
                                [
                                    ft.Text(
                                        (m["name"] or "Поездка")[:30],
                                        size=13,
                                        weight=ft.FontWeight.BOLD,
                                        color=C["text"],
                                    ),
                                    ft.Text(
                                        f"{dist:.1f} км · {date}",
                                        size=11,
                                        color=C["muted"],
                                    ),
                                ],
                                spacing=1,
                                expand=True,
                            ),
                        ],
                        spacing=8,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                )
            )

    def _filter_ghost_picker(self, e) -> None:
        q = (self.ghost_picker_search.value or "").strip().lower()
        if not q:
            metas = self._ghost_pick_metas
        else:
            metas = []
            for m in self._ghost_pick_metas:
                dist = (m["distance_m"] or 0.0) / 1000.0
                blob = f"{m['name']} {m['started_at'] or ''} {dist:.1f}".lower()
                if q in blob:
                    metas.append(m)
        self._fill_ghost_picker(metas)
        self.page.update()

    def _toggle_ghost_pick(self, ride_id: int) -> None:
        if ride_id in self._ghost_pick_sel:
            self._ghost_pick_sel.discard(ride_id)
        else:
            self._ghost_pick_sel.add(ride_id)
        self._filter_ghost_picker(None)

    def _apply_ghost_pick(self, e) -> None:
        metas_by_id = {m["id"]: m for m in self._ghost_pick_metas}
        existing = {g["id"]: g for g in self._ghost_rides}
        # ручные призраки (отрицательные id) не входят в список поездок —
        # сохраняем их как есть
        new_list = [g for g in self._ghost_rides if g["id"] < 0]
        for ride_id in sorted(self._ghost_pick_sel):
            if ride_id in existing:
                new_list.append(existing[ride_id])
                continue
            meta = metas_by_id.get(ride_id)
            if meta is None:
                continue
            ride = db.RideDatabase.load_ride(ride_id)
            if ride and len(ride.points) >= 2:
                dist = (meta["distance_m"] or 0.0) / 1000.0
                new_list.append(
                    {
                        "id": ride_id,
                        "name": f"#{ride_id} · {dist:.1f} км",
                        "points": ride.points,
                        "color": self.GHOST_COLORS[
                            len(new_list) % len(self.GHOST_COLORS)
                        ],
                    }
                )
        self._ghost_rides = new_list
        self._refresh_ghost_chips()
        if self.recording and self.ghost_switch.value:
            self._load_session_ghosts()
        self.ghost_gap_txt.value = self._ghosts_status_text()
        self.page.pop_dialog()
        self.page.update()

    def _remove_ghost(self, ride_id: int) -> None:
        self._ghost_rides = [g for g in self._ghost_rides if g["id"] != ride_id]
        self._refresh_ghost_chips()
        if not self._ghost_rides:
            self.ghost_switch.value = False
            self.ghost_gap_txt.value = "Призраки выключены"
        else:
            self.ghost_gap_txt.value = self._ghosts_status_text()
        if self.recording and self.ghost_switch.value:
            self._load_session_ghosts()
        self.page.update()

    def _clear_ghosts(self, e) -> None:
        self._ghost_rides = []
        self._refresh_ghost_chips()
        self.ghost_switch.value = False
        self.ghost_gap_txt.value = "Призрак: выключен"
        self.ghost_list_txt.value = ""
        if self.recording:
            self.session.clear_ghost()
        self.page.update()

    def _create_custom_ghost(self, speed_kph: float, dist_m: float) -> list:
        """Create synthetic ghost points at constant speed.

        dist_m <= 0 → endless ghost (constant speed, no distance limit).
        """
        from app.core.ride import RidePoint
        from datetime import datetime
        points = []
        speed_ms = speed_kph / 3.6
        if dist_m <= 0:
            # endless: cover 24h at the given speed (far beyond any ride)
            dist_m = speed_ms * 86400.0
        total_time = dist_m / speed_ms
        num_points = min(3000, max(10, int(dist_m / 100)))
        step_m = dist_m / num_points
        for i in range(num_points + 1):
            d = i * step_m
            t = (i / num_points) * total_time
            points.append(RidePoint(
                sec=t,
                lat=None,  # no real coords for a synthetic ghost
                lon=None,
                ele=0.0,
                speed=speed_kph,
                dist=d,
                ts=datetime.now(),
            ))
        return points

    def _on_ghost_go(self, e) -> None:
        """Start the race right from the current point of the ride."""
        if not self.recording:
            self._snack("Гонка: начните тренировку, затем «Запустить призраков»")
            return
        if not self._ghost_rides:
            self._snack("Гонка: добавьте соперников (из истории или ручного)")
            return
        self._load_session_ghosts()
        if not self.session.ghosts:
            self._snack("Гонка: нет призраков")
            return
        if not self.session.start_ghost_now():
            self._snack("Призрак уже позади — его профиль короче вашего пути")
            return
        if not self.ghost_switch.value:
            self.ghost_switch.value = True
        self.race_txt.value = "Гонка начата!"
        self.race_txt.color = C["yellow"]
        self.ghost_bar.visible = True
        self.ghost_bar_txt.value = "Гонка начата"
        self.ghost_bar_txt.color = C["yellow"]
        self.page.run_task(self._speak_status)
        self.page.update()

    def _on_voice(self, e) -> None:
        """Say the current race status on demand (also triggers on tap)."""
        if not self.recording:
            self._snack("Голос: во время тренировки")
            return
        self.page.run_task(self._speak_status, True)

    async def _speak_status(self, on_demand: bool = False) -> None:
        """Speak the race/pace status; silently skip when unsupported."""
        phrase = self.session.status_phrase()
        if phrase is None:
            if on_demand:
                self._snack("Голос: пока нечего озвучить")
            return
        if not await self._announcer.say(phrase):
            if on_demand and not self._announcer.available:
                self._snack("Голос: недоступен (нужна сборка с flet_tts)")
            return
        self.race_txt.value = f"Голос: {phrase}"
        if self.recording:
            self.page.update()

    def _on_mass_apply(self, e) -> None:
        try:
            rider = float(self.rider_mass_field.value or "77")
            bike = float(self.bike_mass_field.value or "13")
        except ValueError:
            self._snack("Вес — число в килограммах")
            return
        if rider < 20 or rider > 250 or bike < 3 or bike > 40:
            self._snack("Странный вес — проверьте значения")
            return
        self._rider_kg, self._bike_kg = rider, bike
        self.session.set_mass(rider_kg=rider, bike_kg=bike)
        self._snack(f"Вес учтён: {rider:.0f} + {bike:.0f} кг")

    def _on_map_toggle(self, e) -> None:
        want = bool(e.control.value)
        if not want:
            self.map_note.value = "Карта: выключена"
            self.train_map_img.visible = False
            self.train_map_footer.visible = False
        else:
            self.map_note.value = "Карта: включена"
        self.page.update()

    def _refresh_route_options(self) -> None:
        options = []
        for m in db.RideDatabase.list_rides():
            dist = (m["distance_m"] or 0.0) / 1000.0
            label = f"#{m['id']} · {dist:.1f} км · {(m['started_at'] or '')[:10]}"
            options.append(ft.dropdown.Option(key=str(m["id"]), text=label))
        self.route_drop.options = options
        if not options:
            self.route_drop.value = None
        self.page.update()

    async def _on_route_import(self, e) -> None:
        files = await self.picker.pick_files(
            dialog_title="Выбрать GPX маршрут",
            allowed_extensions=["gpx"],
            allow_multiple=False,
        )
        if not files:
            return
        f = files[0]
        try:
            if f.path:
                ride = parse_gpx(f.path)
            elif f.bytes:
                tmp = self.data_dir / "import_route.gpx"
                tmp.write_bytes(f.bytes)
                ride = parse_gpx(tmp)
            else:
                raise ValueError("Файл недоступен")
            self._route_points = ride.points
            self._route_name = ride.name or "Маршрут"
            self._route_labels = []
            self.map_note.value = f"Маршрут загружен: {ride.name}, {len(ride.points)} точек"
            self._snack(f"Маршрут загружен: {ride.name}")
        except Exception as ex:
            self._snack(f"Ошибка загрузки маршрута: {ex}")
        self._update_route_ui()
        self.page.update()
        if self._route_points:
            self.page.run_task(self._auto_route_labels)

    def _on_route_pick(self, e) -> None:
        val = e.control.value
        if val:
            ride_id = int(val)
            ride = db.RideDatabase.load_ride(ride_id)
            if ride and ride.points:
                self._route_points = ride.points
                self._route_name = f"{ride.name} · #{ride_id}"
                self._route_labels = []
                self.map_note.value = f"Маршрут: #{ride_id}, {len(ride.points)} точек"
            else:
                self._route_points = None
                self._route_name = ""
                self._route_labels = []
                self.map_note.value = "Маршрут пуст"
        else:
            self._route_points = None
            self._route_name = ""
            self._route_labels = []
            self.map_note.value = "Маршрут не выбран"
        self._update_route_ui()
        self.page.update()
        if self._route_points:
            self.page.run_task(self._auto_route_labels)

    def _on_route_clear(self, e) -> None:
        self._route_points = None
        self._route_name = ""
        self._route_labels = []
        self.route_drop.value = None
        self.map_note.value = "Маршрут сброшен"
        self._update_route_ui()
        self.page.update()

    def _update_route_ui(self) -> None:
        has_route = bool(self._route_points)
        self.nav_btn.disabled = not has_route
        if has_route and self._route_labels:
            names = ", ".join(name for _, _, name in self._route_labels[:4])
            self.route_note.value = f"{self._route_name} · {names}"
        else:
            self.route_note.value = (
                f"Маршрут: {self._route_name} · нажмите «Старт»"
                if has_route
                else "Загрузите GPX или постройте онлайн-маршрут"
            )

    # ------------------------------------------- онлайн-навигатор (OSRM)

    def _open_online_route_dialog(self, e=None) -> None:
        self.route_from_field = ft.TextField(
            label="Откуда",
            hint_text="Например: Москва, Красная площадь",
            dense=True,
            text_style=ft.TextStyle(color=C["text"], size=13),
            label_style=ft.TextStyle(color=C["muted"], size=11),
            hint_style=ft.TextStyle(color=C["muted"], size=11),
            border_color=C["border"],
            focused_border_color=C["accent"],
            cursor_color=C["accent"],
            border_radius=12,
        )
        self.route_to_field = ft.TextField(
            label="Куда",
            hint_text="Например: Коломна",
            dense=True,
            text_style=ft.TextStyle(color=C["text"], size=13),
            label_style=ft.TextStyle(color=C["muted"], size=11),
            hint_style=ft.TextStyle(color=C["muted"], size=11),
            border_color=C["border"],
            focused_border_color=C["accent"],
            cursor_color=C["accent"],
            border_radius=12,
        )
        self.route_via_field = ft.TextField(
            label="Через (необязательно)",
            hint_text="Промежуточная точка",
            dense=True,
            text_style=ft.TextStyle(color=C["text"], size=13),
            label_style=ft.TextStyle(color=C["muted"], size=11),
            hint_style=ft.TextStyle(color=C["muted"], size=11),
            border_color=C["border"],
            focused_border_color=C["accent"],
            cursor_color=C["accent"],
            border_radius=12,
        )
        self.route_build_status = ft.Text(
            "Нужен интернет. Точки ищутся в OpenStreetMap, маршрут строит OSRM.",
            size=11,
            color=C["muted"],
        )
        dialog = ft.AlertDialog(
            modal=True,
            bgcolor=C["card"],
            title=ft.Text(
                "Онлайн-маршрут", size=16, weight=ft.FontWeight.BOLD, color=C["text"]
            ),
            content=ft.Container(
                width=320,
                content=ft.Column(
                    [
                        self.route_from_field,
                        self.route_to_field,
                        self.route_via_field,
                        self.route_build_status,
                    ],
                    spacing=10,
                    tight=True,
                ),
            ),
            actions=[
                ft.TextButton(
                    "Закрыть", on_click=lambda e: self.page.pop_dialog()
                ),
                ft.FilledButton(
                    "Построить",
                    on_click=lambda e: self.page.run_task(self._build_online_route),
                    style=ft.ButtonStyle(bgcolor=C["accent"], color=C["bg"]),
                ),
            ],
        )
        self.page.show_dialog(dialog)

    async def _build_online_route(self) -> None:
        src = (self.route_from_field.value or "").strip()
        dst = (self.route_to_field.value or "").strip()
        via = (self.route_via_field.value or "").strip()
        if not src or not dst:
            self.route_build_status.value = "Укажите точки «Откуда» и «Куда»"
            self.page.update()
            return
        try:
            self.route_build_status.value = "Ищу точки..."
            self.page.update()
            start = await asyncio.to_thread(online_route.geocode, src)
            if not start:
                raise ValueError(f"не найдено: {src}")
            finish = await asyncio.to_thread(online_route.geocode, dst)
            if not finish:
                raise ValueError(f"не найдено: {dst}")
            places = [start[0]]
            if via:
                mid = await asyncio.to_thread(online_route.geocode, via)
                if mid:
                    places.append(mid[0])
            places.append(finish[0])

            self.route_build_status.value = "Строю маршрут..."
            self.page.update()
            data = await asyncio.to_thread(online_route.build_route, places)

            from app.core.ride import RidePoint

            self._route_points = [
                RidePoint(lat=la, lon=lo, ele=0.0) for la, lo in data["coords"]
            ]
            self._route_name = f"{start[0].name} → {finish[0].name}"
            self._route_labels = []
            self.route_title_txt.value = self._route_name
            self.map_note.value = (
                f"Онлайн-маршрут: {self._route_name}, "
                f"{data['distance_m'] / 1000.0:.1f} км"
            )
            self.route_build_status.value = (
                f"Готово: {data['distance_m'] / 1000.0:.1f} км · "
                f"~{data['duration_s'] / 3600.0:.1f} ч в пути"
            )
            self._update_route_ui()
            self.page.pop_dialog()
            self._snack(
                f"Маршрут построен: {data['distance_m'] / 1000.0:.1f} км"
            )
            self.page.update()
            self.page.run_task(
                self._load_route_labels,
                data["coords"],
                start[0].name,
                finish[0].name,
            )
        except Exception as ex:
            self.route_build_status.value = f"Ошибка: {ex}"
            self.page.update()

    def _labels_for_coords(self, coords, start_name=None, end_name=None):
        """Подписи местности с кэшем: повторные запросы не нужны."""
        if not coords:
            return []
        key = (
            round(coords[0][0], 3), round(coords[0][1], 3),
            round(coords[-1][0], 3), round(coords[-1][1], 3),
            len(coords),
        )
        if key in self._label_cache:
            return self._label_cache[key]
        labels = online_route.locality_labels(
            coords, start_name, end_name, spacing_m=25000.0, max_labels=6
        )
        self._label_cache[key] = labels
        return labels

    async def _load_route_labels(
        self, coords, start_name: str, end_name: str
    ) -> None:
        """Подписать города и местность вдоль маршрута (в фоне)."""
        try:
            labels = await asyncio.to_thread(
                self._labels_for_coords, coords, start_name, end_name
            )
            self._route_labels = labels
            self._update_route_ui()
            if self.route_view.visible:
                self._last_map_ts = 0.0
            self.page.update()
        except Exception as ex:
            self._log_quiet("route_labels", str(ex))

    async def _auto_route_labels(self) -> None:
        """Подписи для GPX/истории: города и местность вдоль маршрута."""
        if not self._route_points or self._route_labels:
            return
        coords = [
            (float(p.lat), float(p.lon))
            for p in self._route_points
            if p.lat is not None and p.lon is not None
        ]
        if len(coords) < 2:
            return
        parts = [s.strip() for s in (self._route_name or "").split("→")]
        start = parts[0] if len(parts) == 2 else None
        end = parts[1] if len(parts) == 2 else None
        try:
            labels = await asyncio.to_thread(
                self._labels_for_coords, coords, start, end
            )
        except Exception as ex:
            self._log_quiet("route_labels", str(ex))
            return
        if not labels:
            return
        self._route_labels = labels
        self._update_route_ui()
        if self.route_view.visible:
            self._last_map_ts = 0.0
        self.page.update()

    def _places_for_bounds(self, lat0, lat1, lon0, lon1):
        """Населённые пункты в кадре: из кэша или фоновая загрузка (Overpass)."""
        key = (round(lat0, 2), round(lat1, 2), round(lon0, 2), round(lon1, 2))
        if key in self._places_cache:
            return self._places_cache[key]
        if key not in self._places_pending:
            self._places_pending.add(key)
            self.page.run_task(self._fetch_places, key, (lat0, lat1, lon0, lon1))
        return []

    async def _fetch_places(self, key, bbox) -> None:
        lat0, lat1, lon0, lon1 = bbox
        try:
            places = await asyncio.to_thread(
                online_route.places_in_bounds, lat0, lat1, lon0, lon1
            )
        except Exception:
            places = []
        self._places_cache[key] = places
        self._places_pending.discard(key)

    # -------------------------------------------------------- roads (OSM)

    def _enqueue_roads(self, lat0, lat1, lon0, lon1) -> None:
        """Дороги OSM вокруг кадра: очередь фоновых запросов (по одному).

        Кадр расширяется на 35% — следующий запрос понадобится не сразу,
        а Overpass не получает пачку одновременных запросов.
        """
        sp_lat = max(lat1 - lat0, 1e-6)
        sp_lon = max(lon1 - lon0, 1e-6)
        b0 = lat0 - sp_lat * 0.35
        b1 = lat1 + sp_lat * 0.35
        a0 = lon0 - sp_lon * 0.35
        a1 = lon1 + sp_lon * 0.35
        key = (round((b0 + b1) / 2.0, 2), round((a0 + a1) / 2.0, 2))
        if (b1 - b0) > 0.06 or (a1 - a0) > 0.06:
            return  # обзор всего маршрута — дороги качаем только на крупном плане
        if key in self._roads_cache or key in self._roads_busy:
            return
        self._roads_busy.add(key)
        self._roads_queue.append((key, (b0, b1, a0, a1)))
        if not self._roads_worker_running:
            self._roads_worker_running = True
            self.page.run_task(self._roads_worker)

    async def _roads_worker(self) -> None:
        """Фоновая загрузка дорог: по одному запросу за раз, с паузой."""
        self._roads_worker_running = True
        try:
            while self._roads_queue:
                key, (lat0, lat1, lon0, lon1) = self._roads_queue.pop(0)
                try:
                    roads = await asyncio.to_thread(
                        online_route.roads_in_bounds, lat0, lat1, lon0, lon1
                    )
                except Exception as ex:
                    self._log_error("roads", str(ex))
                    roads = []
                self._roads_busy.discard(key)
                if roads:
                    self._roads_cache[key] = roads
                    if (
                        not self._map_rendering
                        and (self.train_map_img.visible or self.route_map_img.visible)
                    ):
                        self._last_map_ts = 0.0
                        self.page.update()
                        self.page.run_task(self._render_train_map)
                await asyncio.sleep(0.5)
        finally:
            self._roads_worker_running = False

    def _cached_roads(self, lat0, lat1, lon0, lon1) -> list:
        """Дороги из кэша, пересекающие текущий кадр."""
        found: list = []
        for roads in self._roads_cache.values():
            for kind, pts in roads:
                lo_lat = hi_lat = pts[0][0]
                lo_lon = hi_lon = pts[0][1]
                for la, lo in pts[1:]:
                    if la < lo_lat:
                        lo_lat = la
                    elif la > hi_lat:
                        hi_lat = la
                    if lo < lo_lon:
                        lo_lon = lo
                    elif lo > hi_lon:
                        hi_lon = lo
                if lo_lat <= lat1 and hi_lat >= lat0 and lo_lon <= lon1 and hi_lon >= lon0:
                    found.append((kind, pts))
        return found

    def _prefetch_route_roads(self) -> None:
        """Заранее подкачать дороги вдоль маршрута (первые км + финиш)."""
        if not self._route_points:
            return
        pts = [
            (float(p.lat), float(p.lon))
            for p in self._route_points
            if p.lat is not None and p.lon is not None
        ]
        if len(pts) < 2:
            return
        from app.core.analytics import haversine_m

        sampled = [pts[0]]
        acc = 0.0
        prev = pts[0]
        for la, lo in pts[1:]:
            acc += haversine_m(prev[0], prev[1], la, lo)
            prev = (la, lo)
            if acc >= 1500.0 and len(sampled) < 10:
                sampled.append((la, lo))
                acc = 0.0
        if len(sampled) < 2:
            sampled.append(pts[len(pts) // 2])
        sampled.append(pts[-1])
        mid_lat = (pts[0][0] + pts[-1][0]) / 2.0
        cos_lat = max(math.cos(math.radians(mid_lat)), 1e-6)
        d = 0.006
        for la, lo in sampled:
            self._enqueue_roads(
                la - d, la + d, lo - d / cos_lat, lo + d / cos_lat
            )

    # ------------------------------------------------- objects (OSM)

    def _enqueue_features(self, lat0, lat1, lon0, lon1) -> None:
        """Дома/парки/вода вокруг кадра: очередь фоновых запросов (Overpass)."""
        sp_lat = max(lat1 - lat0, 1e-9)
        sp_lon = max(lon1 - lon0, 1e-9)
        b0 = lat0 - sp_lat * 0.25
        b1 = lat1 + sp_lat * 0.25
        a0 = lon0 - sp_lon * 0.25
        a1 = lon1 + sp_lon * 0.25
        key = (round((b0 + b1) / 2.0, 3), round((a0 + a1) / 2.0, 3))
        if (b1 - b0) > 0.03 or (a1 - a0) > 0.03:
            return  # слишком мелкий масштаб — объекты не нужны
        if key in self._features_cache or key in self._features_busy:
            return
        self._features_busy.add(key)
        self._features_queue.append((key, (b0, b1, a0, a1)))
        if not self._features_worker_running:
            self._features_worker_running = True
            self.page.run_task(self._features_worker)

    async def _features_worker(self) -> None:
        self._features_worker_running = True
        try:
            while self._features_queue:
                key, (lat0, lat1, lon0, lon1) = self._features_queue.pop(0)
                try:
                    feats = await asyncio.to_thread(
                        online_route.features_in_bounds, lat0, lat1, lon0, lon1
                    )
                except Exception as ex:
                    self._log_error("features", str(ex))
                    feats = []
                self._features_busy.discard(key)
                if feats:
                    self._features_cache[key] = feats
                    if (
                        not self._map_rendering
                        and (self.train_map_img.visible or self.route_map_img.visible)
                    ):
                        self._request_map_render()
                await asyncio.sleep(0.5)
        finally:
            self._features_worker_running = False

    def _cached_features(self, lat0, lat1, lon0, lon1) -> list:
        """Объекты из кэша, пересекающие текущий кадр."""
        found: list = []
        for feats in self._features_cache.values():
            for item in feats:
                kind, pts = item[0], item[1]
                closed = item[2] if len(item) > 2 else False
                lo_lat = hi_lat = pts[0][0]
                lo_lon = hi_lon = pts[0][1]
                for la, lo in pts[1:]:
                    if la < lo_lat:
                        lo_lat = la
                    elif la > hi_lat:
                        hi_lat = la
                    if lo < lo_lon:
                        lo_lon = lo
                    elif lo > hi_lon:
                        hi_lon = lo
                if lo_lat <= lat1 and hi_lat >= lat0 and lo_lon <= lon1 and hi_lon >= lon0:
                    found.append((kind, pts, closed))
        return found

    def _request_map_render(self) -> None:
        """Перерисовать карту (с учётом уже идущего рендера)."""
        self._map_dirty = True
        if self._map_rendering:
            return
        self._map_dirty = False
        if self.train_map_img.visible or self.route_map_img.visible:
            self.page.run_task(self._render_train_map)

    async def _build_basemap(self, key, bounds, size_px) -> None:
        """Скачать/собрать подложку OSM в фоне и перерисовать карту."""
        try:
            from mobile import tiles as tilemod

            img = await asyncio.to_thread(
                tilemod.build_basemap,
                bounds[0],
                bounds[1],
                bounds[2],
                bounds[3],
                size_px[0],
                size_px[1],
                self._tiles_dir,
            )
            if img is not None:
                self._basemap_cache[key] = img
                while len(self._basemap_cache) > 16:
                    self._basemap_cache.pop(next(iter(self._basemap_cache)))
                if self.train_map_img.visible or self.route_map_img.visible:
                    self._request_map_render()
        except Exception:
            pass
        finally:
            self._basemap_pending.discard(key)

    async def _places_for_ride(self, coords):
        """Подписи для карты поездки по её границам (+ кэш)."""
        lats = [c[0] for c in coords]
        lons = [c[1] for c in coords]
        span = max(max(lats) - min(lats), max(lons) - min(lons), 0.002)
        pad = span * 0.2
        lat0, lat1 = min(lats) - pad, max(lats) + pad
        lon0, lon1 = min(lons) - pad, max(lons) + pad
        key = (round(lat0, 2), round(lat1, 2), round(lon0, 2), round(lon1, 2))
        if key not in self._places_cache:
            try:
                self._places_cache[key] = await asyncio.to_thread(
                    online_route.places_in_bounds, lat0, lat1, lon0, lon1
                )
            except Exception:
                self._places_cache[key] = []
        return self._places_cache[key]

    async def _label_ride_map(self, ride, kind: str, img) -> None:
        """Перерисовать карту поездки с подписями местности (как в картах)."""
        try:
            coords = [
                (float(p.lat), float(p.lon))
                for p in ride.points
                if p.lat is not None and p.lon is not None
            ]
            if len(coords) < 2:
                return
            labels = await self._places_for_ride(coords)
            if not labels:
                # без Overpass — хотя бы обратное геокодирование
                labels = await asyncio.to_thread(self._labels_for_coords, coords)
            if not labels:
                return
            out = self._chart_path(kind)
            await asyncio.to_thread(
                render_ride_map, ride, out, self._route_points, None,
                labels=labels,
            )
            img.src = str(out)
            img.visible = True
            self.page.update()
        except Exception as ex:
            self._log_quiet("map_labels", str(ex))

    async def _on_start(self, e) -> None:
        if self.gps_mode and not self.gps.permission_ok:
            await self.gps.request_permission(want_background=True)
        self.session = RideSession(target_km=self.target_km)
        self.session.use_gps = self.gps_mode and self.gps.permission_ok
        if self._record_km > 0:
            self.session.set_record_distance(self._record_km)
        if self._route_points and not self.session.use_gps:
            # встроенный навигатор: едем по загруженному маршруту
            length_m = self.session.set_route(self._route_points)
            if length_m > 500.0:
                self._set_target(length_m / 1000.0)
                self.session.set_target(length_m / 1000.0)
        if self.ghost_switch.value:
            self._load_session_ghosts()
        self.session.set_mass(rider_kg=self._rider_kg, bike_kg=self._bike_kg)
        self.session.begin()
        self.recording = True
        if self.session.use_gps:
            self.gps.start_stream(self._on_gps_fix)
            self._kick_live_fix()
        try:
            await self.wakelock.enable()
        except Exception:
            pass
        self.btn_start.disabled = True
        self.btn_pause.disabled = False
        self.btn_pause.text = "Пауза"
        self.btn_pause.icon = ft.Icons.PAUSE
        self.btn_finish.disabled = False
        self.rec_txt.color = C["accent"]
        self.gps_status.value = (
            "GPS: запись, фон активен" if self.session.use_gps else "Режим: симуляция"
        )
        self.train_status.value = "Тренировка идёт"

        if self.session.ghosts:
            self.ghost_bar.visible = True
        else:
            self.ghost_bar.visible = False
        self.ghost_bar_txt.value = "Призрак готов"
        self.ghost_bar_txt.color = C["muted"]
        self.ghost_list_txt.value = ""
        if self._route_points:
            self.route_view.visible = True
            self.route_title_txt.value = self._route_name or "Маршрут"
        self.page.run_task(self._render_train_map)
        self.page.update()

    async def _on_pause(self, e) -> None:
        self.session.paused = not self.session.paused
        self.btn_pause.text = "Продолжить" if self.session.paused else "Пауза"
        self.btn_pause.icon = (
            ft.Icons.PLAY_ARROW if self.session.paused else ft.Icons.PAUSE
        )
        self.train_status.value = "Пауза" if self.session.paused else "Тренировка идёт"
        self.page.update()

    async def _on_finish(self, e) -> None:
        await self._finish(save=True)

    async def _finish(self, save: bool = True) -> None:
        ride = self.session.build_ride()
        self.recording = False
        self.gps.stop_stream()
        try:
            await self.wakelock.disable()
        except Exception:
            pass

        saved_id = 0
        if save and len(ride.points) >= 2:
            saved_id = db.RideDatabase.add_ride(ride)
        self._saved_id = saved_id

        report = self.session.build_report()
        self._last_ride = ride
        self._last_report = report
        base = Path(ride.started_at.strftime("ridefolio_%Y%m%d_%H%M%S") if ride.started_at else "ridefolio_ride")
        self._last_base = base.name
        self._export_files()

        # reset the handlebar screen
        self.session = RideSession(target_km=self.target_km)
        self.speed_txt.value = "0.0"
        self.ring_pct.value = "0%"
        self.ring_dist.value = f"0.00 / {self._goal_line_end_m() / 1000.0:.0f} км"
        self._refresh_goal_line()
        self.dist_txt.value = "0.00"
        self.ascent_delta_txt.value = "0"
        self.ascent_delta_txt.color = C["text"]
        self.ascent_gain_txt.value = "+0 / -0"
        self.power_txt.value = "0"
        self.power_30s_txt.value = ""
        self.kcal_txt.value = "0"
        self.rec1_txt.value = "--"
        self.rec5_txt.value = "--"
        self.rec10_txt.value = "--"
        self.rec_custom_txt.value = "--"
        self.rec_custom_note.value = f"отрезок {self._record_km:g} км"
        self.time_txt.value = "0:00"
        self.moving_txt.value = "0:00"
        self.coast_txt.value = "0%"
        self.ghost_list_txt.value = ""
        if not self.ghost_switch.value:
            self.ghost_gap_txt.value = "Призраки выключены"
        else:
            self.ghost_gap_txt.value = self._ghosts_status_text()
        self.ghost_gap_txt.color = C["muted"]
        self.race_txt.value = "Гонка не начата"
        self.race_txt.color = C["muted"]
        self._last_speak_km = -1
        self.btn_start.disabled = False
        self.btn_pause.disabled = True
        self.btn_finish.disabled = True
        self.rec_dot.opacity = 1.0
        self.climb_badge.visible = False
        self.train_map_img.visible = False
        self.train_map_footer.visible = False
        self.route_map_img.visible = False
        self.route_view.visible = False
        self.ghost_bar.visible = False
        self.train_map_note.value = "Карта во время тренировки"
        self.route_speed_txt.value = "0.0"
        self.route_avg_txt.value = "0.0"
        self.route_time_txt.value = "0:00"
        self.route_dist_txt.value = "0.00"
        self.route_left_txt.value = "--"
        self.route_ele_txt.value = "0"
        self.route_ghost_txt.visible = False
        self.route_progress.value = 0.0

        if saved_id:
            self.train_status.value = "Сохранено в историю"
            self._refresh_history()
            self._refresh_ghost_options()
        else:
            self.train_status.value = "Слишком мало данных, не сохранено"

        # build charts off the UI thread, then show the summary
        self.summary_view.visible = True
        self.train_view.visible = False
        self.page.update()
        self.page.run_task(self._render_summary, ride, report)

    def _export_files(self) -> list:
        if not self._last_ride or not self._last_report:
            return []
        paths = export_ride(
            self._last_ride, self._last_report, self.export_dir, self._last_base
        )
        return paths

    def _chart_path(self, kind: str) -> Path:
        """Уникальный путь для PNG: Flet не перечитывает файл с тем же src."""
        self._chart_seq += 1
        for old in self.data_dir.glob(f"{kind}_v*.png"):
            try:
                old.unlink()
            except OSError:
                pass
        return self.data_dir / f"{kind}_v{self._chart_seq}.png"

    async def _render_summary(self, ride, report) -> None:
        self._fill_summary(ride, report)
        self.su_speed_img.visible = False
        self.su_ele_img.visible = False
        self.su_grade_img.visible = False
        self.su_power_img.visible = False
        self.su_kcal_img.visible = False
        self.su_map_img.visible = False
        self.page.update()
        speed_p = self._chart_path("summary_speed")
        ele_p = self._chart_path("summary_ele")
        grade_p = self._chart_path("summary_grade")
        power_p = self._chart_path("summary_power")
        kcal_p = self._chart_path("summary_kcal")
        map_p = self._chart_path("summary_map")
        record_m = self._record_km * 1000.0 if self._record_km > 0 else None
        try:
            await asyncio.to_thread(render_speed_chart, ride, speed_p, record_m)
            await asyncio.to_thread(render_elevation_chart, ride, ele_p, record_m)
            await asyncio.to_thread(render_gradient_histogram, ride, grade_p)
            await asyncio.to_thread(render_power_chart, ride, power_p)
            await asyncio.to_thread(render_kcal_chart, ride, kcal_p)
            ghost_pts = self._ghost_rides[0]["points"] if self._ghost_rides else None
            await asyncio.to_thread(
                render_ride_map, ride, map_p,
                self._route_points, ghost_pts,
            )
        except Exception as ex:
            self._log_error("summary", str(ex))
        self.su_speed_img.src = str(speed_p)
        self.su_speed_img.visible = True
        self.su_ele_img.src = str(ele_p)
        self.su_ele_img.visible = True
        self.su_grade_img.src = str(grade_p)
        self.su_grade_img.visible = True
        self.su_power_img.src = str(power_p)
        self.su_power_img.visible = True
        self.su_kcal_img.src = str(kcal_p)
        self.su_kcal_img.visible = True
        self.su_map_img.src = str(map_p)
        self.su_map_img.visible = True
        self.page.update()
        # подписи местности на карте (фоном, если есть интернет)
        self.page.run_task(self._label_ride_map, ride, "summary_map", self.su_map_img)

    # ------------------------------------------------------ карта: жесты
    #
    # Flet/Flutter запрещает одновременно pan- и scale-распознаватели
    # («scale супerset pan»), поэтому перемещение и зум идут через
    # on_scale_*: focal_point_delta двигает карту, scale — приближает.

    def _wrap_map_gestures(self, image: ft.Image) -> ft.GestureDetector:
        return ft.GestureDetector(
            content=image,
            on_scale_start=self._on_map_scale_start,
            on_scale_update=self._on_map_scale_update,
            on_scale_end=self._on_map_scale_end,
            on_scroll=self._on_map_scroll,
            on_double_tap=self._on_map_recenter,
        )

    def _on_map_scale_start(self, e) -> None:
        self._pan_dx = 0.0
        self._pan_dy = 0.0
        if self._map_span is not None:
            self._pinch_span = self._map_span
        elif self._cam_bounds is not None:
            self._pinch_span = self._cam_bounds[1] - self._cam_bounds[0]
        else:
            self._pinch_span = None

    def _on_map_scale_update(self, e) -> None:
        fp = getattr(e, "focal_point_delta", None)
        if fp is not None:
            self._pan_dx += float(getattr(fp, "x", 0.0) or 0.0)
            self._pan_dy += float(getattr(fp, "y", 0.0) or 0.0)
        scale = float(getattr(e, "scale", 1.0) or 1.0)
        zoomed = False
        if scale > 0.0 and abs(scale - 1.0) > 1e-3 and self._pinch_span:
            self._set_zoom(self._pinch_span / scale)
            zoomed = True
        now = time.time()
        if now - self._last_pan_render > 0.30 and (
            self._pan_dx or self._pan_dy or zoomed
        ):
            self._last_pan_render = now
            if self._pan_dx or self._pan_dy:
                self._apply_pan()
            else:
                self._request_map_render()

    def _on_map_scale_end(self, e) -> None:
        self._pinch_span = None
        if self._pan_dx or self._pan_dy:
            self._apply_pan()
        else:
            self._request_map_render()

    def _on_map_scroll(self, e) -> None:
        d = getattr(e, "scroll_delta", None)
        dy = float(getattr(d, "y", 0.0) or 0.0) if d is not None else 0.0
        if dy == 0.0:
            return
        base = self._map_span
        if base is None and self._cam_bounds is not None:
            base = self._cam_bounds[1] - self._cam_bounds[0]
        if base is None:
            return
        self._set_zoom(base * (1.18 if dy > 0 else 1.0 / 1.18))
        self._request_map_render()

    def _set_zoom(self, span: float) -> None:
        self._map_span = max(0.0006, min(0.6, span))
        if self._cam_bounds is not None:
            lat0, lat1, lon0, lon1 = self._cam_bounds
            self._map_center = ((lat0 + lat1) / 2.0, (lon0 + lon1) / 2.0)
        self._map_follow = False

    def _apply_pan(self) -> None:
        """Сдвинуть камеру на накопленную панораму (пиксели → градусы)."""
        if self._cam_bounds is None:
            return
        lat0, lat1, lon0, lon1 = self._cam_bounds
        span_lat = lat1 - lat0
        span_lon = lon1 - lon0
        width = float(getattr(self.page, "width", None) or 400.0)
        height = float(getattr(self.page, "height", None) or 800.0)
        c_lat = (lat0 + lat1) / 2.0 + self._pan_dy / max(height, 1.0) * span_lat
        c_lon = (lon0 + lon1) / 2.0 - self._pan_dx / max(width, 1.0) * span_lon
        self._pan_dx = 0.0
        self._pan_dy = 0.0
        self._map_follow = False
        self._map_center = (c_lat, c_lon)
        if self._map_span is None:
            self._map_span = span_lat
        self._request_map_render()

    def _on_map_recenter(self, e) -> None:
        self._map_follow = True
        self._map_center = None
        self._map_span = None
        self._pinch_span = None
        self._pan_dx = 0.0
        self._pan_dy = 0.0
        self._request_map_render()

    async def _render_train_map(self) -> None:
        """Живая карта в светлом стиле «Яндекс Карт»: маршрут, призрак, вы."""
        if self._map_rendering:
            return
        self._map_rendering = True
        try:
            import math

            import numpy as np
            import matplotlib
            matplotlib.use("Agg")
            import matplotlib.pyplot as plt
            from matplotlib.patches import Ellipse, Polygon

            dpi = 80
            big = self.route_view.visible
            size_px = (760, 1000) if big else (720, 460)
            fig = plt.figure(figsize=(size_px[0] / dpi, size_px[1] / dpi), dpi=dpi)
            ax = fig.add_subplot(111)
            ax.set_facecolor(MAP["bg"])
            ax.axis("off")
            fig.subplots_adjust(left=0, right=1, top=1, bottom=0)

            def coords(points):
                return [
                    (float(p.lat), float(p.lon))
                    for p in points
                    if p.lat is not None and p.lon is not None
                ]

            route_coords = coords(self._route_points) if self._route_points else []
            ghost_layers = []
            for g in self._ghost_rides:
                gc = coords(g["points"])
                if gc:
                    ghost_layers.append((gc, g["color"]))
            ghost_all = [c for pts, _ in ghost_layers for c in pts]
            ride_coords = []
            if self.session.points:
                pts = self.session.points[:: max(1, len(self.session.points) // 300)]
                ride_coords = coords(pts)
                tail = coords(self.session.points[-1:])
                if tail and (not ride_coords or tail[-1] != ride_coords[-1]):
                    ride_coords += tail

            # --- позиция «Я»: живой GPS-фикс (с курсом) или последняя точка трека
            me_lat = me_lon = None
            me_heading = None
            me_acc = None
            live = self._live_fix
            if (
                live is not None
                and getattr(live, "lat", None) is not None
                and getattr(live, "lon", None) is not None
            ):
                me_lat, me_lon = float(live.lat), float(live.lon)
                if getattr(live, "accuracy_m", None) is not None:
                    try:
                        me_acc = float(live.accuracy_m)
                    except Exception:
                        me_acc = None
                if getattr(live, "heading", None) is not None:
                    me_heading = float(live.heading)
            elif ride_coords:
                me_lat, me_lon = ride_coords[-1]

            # привязка к маршруту: если фикс рядом с линией — ставим на неё
            if route_coords and me_lat is not None:
                from app.core.analytics import haversine_m

                best_j = None
                best_d = float("inf")
                for j, (la, lo) in enumerate(route_coords):
                    dd = haversine_m(me_lat, me_lon, la, lo)
                    if dd < best_d:
                        best_d, best_j = dd, j
                if best_j is not None and best_d <= max(me_acc or 0.0, 25.0):
                    me_lat, me_lon = route_coords[best_j]

            all_c = route_coords + ghost_all + ride_coords
            if me_lat is not None:
                all_c = all_c + [(me_lat, me_lon)]
            if not all_c:
                self.train_map_img.visible = False
                self.train_map_footer.visible = False
                self.train_map_note.value = "Нет координат для карты"
                self.page.update()
                return

            lats = [c[0] for c in all_c]
            lons = [c[1] for c in all_c]
            all_lat0, all_lat1 = min(lats), max(lats)
            all_lon0, all_lon1 = min(lons), max(lons)
            cos_lat = math.cos(math.radians((all_lat0 + all_lat1) / 2.0))

            # --- камера -----------------------------------------------------
            if self.route_view.visible and route_coords:
                # Навигатор: кадр вокруг маршрута, масштаб — пальцами
                # (InteractiveViewer) или кнопками «+»/«−».
                zf = max(0.08, min(2.0, getattr(self, "_nav_zoom", 1.0)))
                cy = (all_lat0 + all_lat1) / 2.0
                cx = (all_lon0 + all_lon1) / 2.0
                x_span = max((all_lon1 - all_lon0) * cos_lat, 0.0015) * zf
                y_span = max(all_lat1 - all_lat0, 0.0015) * zf
                if x_span / y_span > size_px[0] / size_px[1]:
                    x_half = x_span * 0.5 * 1.12
                    y_half = x_half * size_px[1] / size_px[0]
                else:
                    y_half = y_span * 0.5 * 1.12
                    x_half = y_half * size_px[0] / size_px[1]
                lat0, lat1 = cy - y_half, cy + y_half
                lon0 = cx - x_half / max(cos_lat, 1e-6)
                lon1 = cx + x_half / max(cos_lat, 1e-6)
            elif me_lat is not None:
                fallback_speed = 0.0
                if self.session and self.session.points:
                    try:
                        fallback_speed = float(self.session.points[-1].speed or 0.0)
                    except Exception:
                        fallback_speed = 0.0
                lat0, lat1, lon0, lon1 = follow_camera(
                    me_lat,
                    me_lon,
                    cos_lat,
                    size_px,
                    live_speed_ms=getattr(live, "speed_ms", None),
                    fallback_speed_kph=fallback_speed,
                    ride_coords=ride_coords,
                    route_coords=route_coords,
                    me_heading=me_heading,
                )
            else:
                span = max(
                    all_lat1 - all_lat0, (all_lon1 - all_lon0) * cos_lat, 0.002
                )
                lat0, lat1 = all_lat0 - span * 0.15, all_lat1 + span * 0.15
                lon0, lon1 = all_lon0 - span * 0.15, all_lon1 + span * 0.15
            span_lat = lat1 - lat0

            # --- подложка: растровые тайлы OSM (дома, дороги, парки, вода) ----
            # Не ждём загрузку тайлов: рисуем сетку сразу, а картинку подставим,
            # когда фон докачается (иначе без интернета карта «висит» и не видна).
            basemap = None
            _bm_key = (
                round(lat0, 3),
                round(lat1, 3),
                round(lon0, 3),
                round(lon1, 3),
                size_px,
            )
            basemap = self._basemap_cache.get(_bm_key)
            if basemap is None and _bm_key not in self._basemap_pending:
                self._basemap_pending.add(_bm_key)
                self.page.run_task(
                    self._build_basemap,
                    _bm_key,
                    (lat0, lat1, lon0, lon1),
                    size_px,
                )
            if basemap is not None:
                ax.imshow(
                    np.asarray(basemap),
                    extent=[lon0 * cos_lat, lon1 * cos_lat, lat0, lat1],
                    aspect="auto",
                    zorder=0,
                    interpolation="bilinear",
                )
            else:
                # без интернета/кэша — светлый фон с лёгкой сеткой «кварталов»
                step = 0.001 if span_lat < 0.02 else 0.005
                gx = math.floor(lon0 / step) * step
                while gx < lon1:
                    ax.axvline(gx * cos_lat, color="#D8DCE1", linewidth=0.8, zorder=0.4)
                    gx += step
                gy = math.floor(lat0 / step) * step
                while gy < lat1:
                    ax.axhline(gy, color="#D8DCE1", linewidth=0.8, zorder=0.4)
                    gy += step
            ax.set_xlim(lon0 * cos_lat, lon1 * cos_lat)
            ax.set_ylim(lat0, lat1)

            def plot_line(pts, color, lw, z, alpha=1.0, dashed=False, casing=False):
                if not pts:
                    return
                if len(pts) == 1:
                    ax.scatter(
                        [pts[0][1] * cos_lat], [pts[0][0]], s=26,
                        color=color, zorder=z,
                    )
                    return
                arr = np.array(pts)
                if casing:
                    ax.plot(
                        arr[:, 1] * cos_lat, arr[:, 0], color="#05070A",
                        linewidth=lw + 3.4, alpha=0.9, zorder=z - 1,
                        solid_capstyle="round",
                    )
                ax.plot(
                    arr[:, 1] * cos_lat, arr[:, 0], color=color, linewidth=lw,
                    alpha=alpha, zorder=z, solid_capstyle="round",
                    linestyle="--" if dashed else "-",
                )

            # маршрут: пройденное — серое, впереди — неоновый лайм
            if route_coords:
                best_i = 0
                if ride_coords:
                    last = ride_coords[-1]
                    best_d = float("inf")
                    for i, (la, lo) in enumerate(route_coords):
                        dd = (la - last[0]) ** 2 + (lo - last[1]) ** 2
                        if dd < best_d:
                            best_d = dd
                            best_i = i
                plot_line(route_coords[: best_i + 1], C["route_done"], 3.2, 4.2, 0.95)
                plot_line(
                    route_coords[best_i:], C["route"], 4.6, 5.0, 1.0, casing=True
                )

            # призраки — пунктир своего цвета
            for gi, (gpts, gcolor) in enumerate(ghost_layers):
                plot_line(gpts, gcolor, 2.4, 4.6 + gi * 0.05, 0.95, dashed=True)

            # собственный трек — лаймово-зелёный
            if ride_coords:
                plot_line(ride_coords, C["green"], 3.0, 6, 0.95)

            # подписи городов и местности (как в Google Картах)
            places = [(la, lo, name, 2) for la, lo, name in self._route_labels]
            places += self._places_for_bounds(lat0, lat1, lon0, lon1)
            draw_place_labels(
                ax, places, lat0, lat1, lon0, lon1, cos_lat, MAP["bg"]
            )

            # старт / финиш маршрута
            if route_coords:
                s_lat, s_lon = route_coords[0]
                f_lat, f_lon = route_coords[-1]
                ax.scatter(
                    [s_lon * cos_lat], [s_lat], s=60, color=C["start"],
                    edgecolors="#FFFFFF", zorder=10, marker="o", linewidth=2,
                )
                ax.scatter(
                    [f_lon * cos_lat], [f_lat], s=60, color=C["finish"],
                    edgecolors="#FFFFFF", zorder=10, marker="o", linewidth=2,
                )

            # «Я» на карте: жёлтая стрелка по курсу + круг точности GPS
            if me_lat is not None:
                me_r = span_lat * 0.013
                xp, yp = me_lon * cos_lat, me_lat
                if me_acc and 1.0 < me_acc < 50000.0:
                    acc_deg = me_acc / 111320.0
                    ax.add_patch(
                        Ellipse(
                            (xp, yp),
                            width=2.0 * acc_deg * cos_lat,
                            height=2.0 * acc_deg,
                            facecolor=C["my"],
                            edgecolor=C["my"],
                            alpha=0.16,
                            linewidth=1.0,
                            zorder=8,
                        )
                    )
                dir_rad = None
                if me_heading is not None:
                    dir_rad = math.radians(me_heading)
                elif len(ride_coords) >= 3:
                    dl = (me_lon - ride_coords[-3][1]) * cos_lat
                    dt = me_lat - ride_coords[-3][0]
                    n = math.hypot(dl, dt)
                    if n > 1e-9:
                        dir_rad = math.atan2(dl, dt)
                if dir_rad is None:
                    dir_rad = 0.0  # курс неизвестен — стрелка смотрит вверх
                sx, sy = math.sin(dir_rad), math.cos(dir_rad)
                px, py = -sy, sx
                ah = me_r * 2.4
                aw = me_r * 1.1
                base = 0.55
                tip = (xp + sx * ah, yp + sy * ah)
                b0 = (
                    xp - sx * ah * base - px * aw,
                    yp - sy * ah * base - py * aw,
                )
                b1 = (
                    xp - sx * ah * base + px * aw,
                    yp - sy * ah * base + py * aw,
                )
                ax.add_patch(
                    Polygon(
                        np.array([tip, b1, b0]),
                        closed=True,
                        facecolor=C["me"],
                        edgecolor="#FFFFFF",
                        linewidth=2.2,
                        zorder=14,
                    )
                )

            out_path = self._chart_path("live_map")
            fig.savefig(str(out_path), facecolor=MAP["bg"], dpi=dpi)
            plt.close(fig)

            self.train_map_img.src = str(out_path)
            self.train_map_img.visible = True
            self.train_map_footer.visible = True
            if route_coords:
                self.route_map_img.src = str(out_path)
                self.route_map_img.visible = True

            info_parts = []
            if route_coords:
                info_parts.append("Маршрут")
            if ghost_layers:
                info_parts.append(f"Призраки: {len(ghost_layers)}")
            if me_lat is not None:
                info_parts.append("Вы")
            if basemap is not None:
                info_parts.append("карта OSM")
            self.train_map_note.value = (
                " · ".join(info_parts) if info_parts
                else "Карта: потяните, чтобы сдвинуть · 2 тапа — к себе"
            )
        except Exception as ex:
            self.train_map_img.visible = False
            self.train_map_footer.visible = False
            self.train_map_note.value = f"Ошибка карты: {ex}"
            self._log_error("train_map", str(ex))
        finally:
            self._map_rendering = False
        if self._map_dirty:
            self._map_dirty = False
            if self.train_map_img.visible or self.route_map_img.visible:
                self.page.run_task(self._render_train_map)
        self.page.update()

    # ---------------------------------------------------- GPS live fix «Я»

    def _on_gps_fix(self, fix) -> None:
        """Потоковый GPS-фикс: кэшируем для маркера «Я», потом в движок."""
        self._live_fix = fix
        self.session.add_fix(fix)

    def _kick_live_fix(self) -> None:
        """Запустить фоновое обновление позиции «Я» (навигатор до старта)."""
        if self._live_fix_loop_running or not self.gps.available:
            return
        self._live_fix_loop_running = True
        self.page.run_task(self._live_fix_loop)

    async def _live_fix_loop(self) -> None:
        """Пока открыт навигатор/идёт запись — держим последнюю координату.

        Во время записи позицию приносит потоковый колбэк ``_on_gps_fix``,
        здесь же только дозаправка из дешёвого кэша ``get_last_known_position``
        (GPS-приёмник не просыпается, аккумулятор не тратится).
        """
        try:
            while self.route_view.visible or self.recording:
                if (
                    self.gps.available
                    and self.gps.permission_ok
                    and not self.gps.streaming
                ):
                    fix = await self.gps.last_known_fix()
                    if fix is not None:
                        self._live_fix = fix
                        if (
                            self.route_view.visible
                            and not self.recording
                            and self.route_map_img.visible
                        ):
                            self.page.run_task(self._render_train_map)
                await asyncio.sleep(2.5)
        except Exception:
            pass
        finally:
            self._live_fix_loop_running = False

    # ---------------------------------------------------------- exporting

    async def _on_save_gpx(self, e) -> None:
        if not self._last_ride:
            return
        path = await self.picker.save_file(
            dialog_title="Сохранить GPX",
            file_name=f"{self._last_base}.gpx",
            allowed_extensions=["gpx"],
        )
        if not path:
            return
        try:
            await asyncio.to_thread(write_gpx, self._last_ride, path)
            self._snack("GPX сохранён — можно загрузить в Strava/Garmin")
        except Exception as ex:
            self._snack(f"Ошибка: {ex}")

    async def _on_save_json(self, e) -> None:
        if not self._last_report:
            return
        path = await self.picker.save_file(
            dialog_title="Сохранить отчёт",
            file_name=f"{self._last_base}.json",
            allowed_extensions=["json"],
        )
        if not path:
            return
        try:
            await asyncio.to_thread(write_json_report, self._last_report, path)
            self._snack("Отчёт JSON сохранён")
        except Exception as ex:
            self._snack(f"Ошибка: {ex}")

    async def _on_share(self, e) -> None:
        paths = self._export_files()
        if not paths:
            self._snack("Нет файлов для экспорта")
            return
        try:
            await self.share.share_files(
                [ft.ShareFile.from_path(str(p), name=p.name) for p in paths],
                title="Ridefolio: тренировка",
                text=f"Трек: {self._last_base}",
            )
        except Exception as ex:
            self._snack(f"Ошибка шаринга: {ex}")

    # ------------------------------------------------------------ live loop

    def _update_train(self) -> None:
        st = self.session.state()
        self.speed_txt.value = f"{st['speed_kph']:.1f}"
        self.route_speed_txt.value = f"{st['speed_kph']:.1f}"
        self.route_time_txt.value = fmt_dur(st["elapsed_s"])
        self.route_avg_txt.value = f"{st['avg_kph']:.1f}"
        self.route_dist_txt.value = f"{st['distance_m'] / 1000.0:.2f}"
        self.route_ele_txt.value = f"{st['elev_delta_m']:+.0f}"
        if st.get("route_active"):
            self.route_left_txt.value = f"{st['route_left_m'] / 1000.0:.1f}"
            self.route_progress.value = float(st["route_progress"])
        else:
            self.route_left_txt.value = "--"
        # линия под картой: сколько осталось до финиша
        if st.get("route_active"):
            self.train_map_left_txt.value = (
                f"Осталось {st['route_left_m'] / 1000.0:.1f} км"
            )
            self.train_map_prog.value = float(st["route_progress"])
        else:
            total_m = max(self.target_km, 0.0) * 1000.0
            done = float(st["distance_m"])
            left_m = max(0.0, total_m - done)
            self.train_map_left_txt.value = f"Осталось {left_m / 1000.0:.1f} км"
            self.train_map_prog.value = (
                min(1.0, done / total_m) if total_m > 0 else 0.0
            )
        self.ring_pct.value = f"{st['percent']:.0f}%"
        self.ring_dist.value = (
            f"{st['distance_m'] / 1000.0:.2f} / {self._goal_line_end_m() / 1000.0:.0f} км"
        )
        self._refresh_goal_line()
        self.dist_txt.value = f"{st['distance_m'] / 1000.0:.2f}"
        self.ascent_delta_txt.value = f"{st['elev_delta_m']:+.0f}"
        self.ascent_delta_txt.color = (
            C["green"] if st["elev_delta_m"] >= 0 else C["accent"]
        )
        self.ascent_gain_txt.value = (
            f"+{st['elev_gain_m']:.0f} / -{st['elev_loss_m']:.0f}"
        )
        self.power_txt.value = f"{st['power_w']:.0f}"
        self.power_30s_txt.value = f"30с: {st['power_30s_w']:.0f}"
        self.kcal_txt.value = f"{st.get('kcal', 0.0):.0f}"
        self.time_txt.value = fmt_dur(st["elapsed_s"])
        self.moving_txt.value = fmt_dur(st["moving_s"])
        self.coast_txt.value = f"{st['coasting_pct']:.0f}%"
        # компактный шрифт для времени > 1 часа, чтобы не вылезать за карточку
        for t in (self.time_txt, self.moving_txt, self.route_time_txt):
            s = t.value
            t.size = 17 if s.count(":") >= 2 else 24
        recs = st.get("records", {})
        self.rec1_txt.value = (
            f"{recs[1000]['speed_kph']:.1f}"
            if recs.get(1000, {}).get("speed_kph")
            else "--"
        )
        self.rec5_txt.value = (
            f"{recs[5000]['speed_kph']:.1f}"
            if recs.get(5000, {}).get("speed_kph")
            else "--"
        )
        self.rec10_txt.value = (
            f"{recs[10000]['speed_kph']:.1f}"
            if recs.get(10000, {}).get("speed_kph")
            else "--"
        )
        custom = recs.get(self._record_km * 1000.0, {})
        if custom.get("speed_kph"):
            self.rec_custom_txt.value = f"{custom['speed_kph']:.1f}"
            self.rec_custom_note.value = (
                f"с {custom['start_m'] / 1000.0:.2f} "
                f"по {custom['end_m'] / 1000.0:.2f} км"
            )
        else:
            self.rec_custom_txt.value = "--"
            self.rec_custom_note.value = f"отрезок {self._record_km:g} км: ищем..."
        gap = st.get("ghost_gap_s")
        if gap is not None and self.ghost_switch.value:
            if gap > 0:
                self.ghost_gap_txt.value = f"Ближайший призрак: отстаём {fmt_gap(gap)}"
                self.ghost_gap_txt.color = C["accent"]
            else:
                self.ghost_gap_txt.value = f"Ближайший призрак: впереди {fmt_gap(gap)}"
                self.ghost_gap_txt.color = C["green"]
        # список всех соперников
        if st.get("ghost_racing") and st.get("ghost_list"):
            lines = []
            for rival in sorted(
                st["ghost_list"],
                key=lambda r: r["time_delta_s"],
                reverse=True,
            ):
                if rival["time_delta_s"] <= 0:
                    lines.append(f"{rival['name']}: впереди {fmt_gap(rival['time_delta_s'])}")
                else:
                    lines.append(f"{rival['name']}: позади {fmt_gap(rival['time_delta_s'])}")
            self.ghost_list_txt.value = "\n".join(lines)
        elif not st.get("ghost_racing"):
            self.ghost_list_txt.value = ""
        if st.get("ghost_racing"):
            t_delta = st.get("ghost_time_delta_s")
            d_delta = st.get("ghost_distance_delta_m")
            if t_delta is not None and d_delta is not None:
                if t_delta <= 0:
                    self.race_txt.value = (
                        f"Гонка: впереди {fmt_gap(t_delta)} (+{d_delta:.0f} м)"
                    )
                    self.race_txt.color = C["green"]
                    self.ghost_bar_txt.value = (
                        f"Призрак: впереди {fmt_gap(t_delta)} (+{d_delta:.0f} м)"
                    )
                    self.ghost_bar_txt.color = C["green"]
                else:
                    self.race_txt.value = (
                        f"Гонка: позади {fmt_gap(t_delta)} "
                        f"({d_delta:.0f} м до призрака)"
                    )
                    self.race_txt.color = C["accent"]
                    self.ghost_bar_txt.value = (
                        f"Призрак: позади {fmt_gap(t_delta)} "
                        f"({d_delta:.0f} м до призрака)"
                    )
                    self.ghost_bar_txt.color = C["accent"]
        elif gap is not None and self.ghost_switch.value:
            self.ghost_bar_txt.value = self.ghost_gap_txt.value
            self.ghost_bar_txt.color = self.ghost_gap_txt.color
        if self.recording and self.session.ghosts and self.ghost_bar.visible:
            self.ghost_bar_txt.value = self.ghost_bar_txt.value or "Призрак готов"
            self.ghost_bar_txt.color = self.ghost_bar_txt.color or C["muted"]
        # призраки в режиме навигатора
        if self._ghost_rides:
            self.route_ghost_txt.visible = True
            n_rivals = len(self._ghost_rides)
            if gap is not None:
                if gap > 0:
                    self.route_ghost_txt.value = (
                        f"Призраки ({n_rivals}): отстаём на {fmt_gap(gap)}"
                    )
                    self.route_ghost_txt.color = C["accent"]
                else:
                    self.route_ghost_txt.value = (
                        f"Призраки ({n_rivals}): впереди на {fmt_gap(gap)}"
                    )
                    self.route_ghost_txt.color = C["green"]
            else:
                self.route_ghost_txt.value = f"Призраки ({n_rivals}): готовы к гонке"
                self.route_ghost_txt.color = C["muted"]
        else:
            self.route_ghost_txt.visible = False
        km = int(st["distance_m"] // 1000)
        if self.recording and km != self._last_speak_km:
            self._last_speak_km = km
            if km > 0 and st.get("ghost_racing"):
                self.page.run_task(self._speak_status)
        if st["climbs_count"]:
            self.climb_badge.visible = True
            self.climb_badge.content = ft.Text(
                f"Подъём: {st['last_climb']} · {st['climbs_count']} шт",
                size=12, weight=ft.FontWeight.BOLD, color=C["yellow"],
            )
        if self.session.use_gps:
            if self.gps.streaming:
                self.gps_status.value = "GPS: запись, фон активен"
            else:
                self.gps_status.value = "GPS: нет сигнала"
        
        # --- live map rendering during training (троттлинг: раз в 3 с) ---
        if self.recording and (self._route_points or self._ghost_rides or self.session.points):
            now = time.monotonic()
            if now - self._last_map_ts >= 3.0 and not self._map_rendering:
                self._last_map_ts = now
                self.page.run_task(self._render_train_map)

        self.page.update()

    async def _loop(self) -> None:
        blink = False
        last = time.monotonic()
        while True:
            await asyncio.sleep(0.5)
            now = time.monotonic()
            dt = now - last
            last = now
            if not self.recording:
                continue
            try:
                if self.session.use_gps:
                    # fallback polling for platforms without a position stream
                    if not self.gps.streaming:
                        fix = await self.gps.get_fix()
                        if fix is not None:
                            self._on_gps_fix(fix)
                else:
                    # симуляция / езда по маршруту без GPS: двигаем время
                    self.session.tick(dt)
                blink = not blink
                self.rec_dot.opacity = 1.0 if blink else 0.12
                self._update_train()
                if self.session.finished:
                    await self._finish(save=True)
            except Exception as ex:
                self._log_error("loop", str(ex))

    # ------------------------------------------------------ history tab

    def _build_history_tab(self) -> ft.Container:
        header = ft.Row(
            [
                ft.Text("История поездок", size=18, weight=ft.FontWeight.BOLD, color=C["text"], expand=True),
                ft.IconButton(ft.Icons.UPLOAD_FILE, tooltip="Импорт GPX", on_click=self._on_import),
                ft.IconButton(ft.Icons.DELETE_FOREVER, tooltip="Очистить всё", on_click=self._on_clear_all),
            ]
        )
        self.history_list = ft.Column(spacing=6, scroll=ft.ScrollMode.AUTO)
        self.list_container = ft.Container(
            content=self.history_list, expand=True, visible=True
        )
        self.detail_container = ft.Container(
            content=ft.Column(), expand=True, visible=False
        )
        return ft.Container(
            expand=True,
            visible=False,
            padding=ft.padding.Padding(top=28, right=8, bottom=8, left=8),
            content=ft.Column(
                [header, ft.Stack([self.list_container, self.detail_container], expand=True)],
                spacing=8,
            ),
        )

    def _refresh_history(self) -> None:
        metas = db.RideDatabase.list_rides()
        self.history_list.controls.clear()
        if not metas:
            self.history_list.controls.append(
                ft.Text("Пока нет поездок", color=C["muted"], italic=True)
            )
        else:
            for m in metas:
                self.history_list.controls.append(self._make_tile(m))
        self.page.update()

    def _make_tile(self, meta: dict) -> ft.Container:
        dist = (meta["distance_m"] or 0.0) / 1000.0
        dur = fmt_dur(meta["duration_s"] or 0.0)
        avg = meta["avg_speed_kph"] or 0.0
        asc = meta["elevation_gain_m"] or 0.0
        date = (meta["started_at"] or meta["created_at"] or "")[:16]
        return ft.Container(
            bgcolor=C["card"],
            border_radius=10,
            padding=12,
            on_click=lambda e, rid=meta["id"]: self._open_ride(rid),
            content=ft.Column(
                [
                    ft.Row(
                        [
                            ft.Text(meta["name"], size=14, weight=ft.FontWeight.BOLD, color=C["text"], expand=True),
                            ft.Icon(ft.Icons.CHEVRON_RIGHT, color=C["muted"], size=18),
                        ]
                    ),
                    ft.Text(
                        f"{dist:.2f} км · {dur} · {avg:.1f} км/ч · +{asc:.0f} м · {date}",
                        size=12,
                        color=C["muted"],
                    ),
                ],
                spacing=2,
            ),
        )

    def _open_ride(self, ride_id: int) -> None:
        ride = db.RideDatabase.load_ride(ride_id)
        if not ride:
            return
        self._detail_ride_id = ride_id
        meta = None
        for m in db.RideDatabase.list_rides():
            if m["id"] == ride_id:
                meta = m
                break
        dist = (meta["distance_m"] or 0.0) / 1000.0 if meta else 0.0
        dur = fmt_dur(meta["duration_s"] or 0.0) if meta else "--"
        avg = (meta["avg_speed_kph"] or 0.0) if meta else 0.0
        mx = (meta["max_speed_kph"] or 0.0) if meta else 0.0
        asc = (meta["elevation_gain_m"] or 0.0) if meta else 0.0

        self._detail_speed_img = ft.Image(src="", visible=False)
        self._detail_ele_img = ft.Image(src="", visible=False)
        self._detail_power_img = ft.Image(src="", visible=False)
        self._detail_map_img = ft.Image(src="", visible=False)

        info_row = ft.Row(
            spacing=6,
            controls=[
                _metric("Дистанция, км", ft.Text(f"{dist:.2f}", size=20, weight=ft.FontWeight.BOLD, color=C["text"])),
                _metric("Время", ft.Text(dur, size=20, weight=ft.FontWeight.BOLD, color=C["text"])),
                _metric("Средняя", ft.Text(f"{avg:.1f}", size=20, weight=ft.FontWeight.BOLD, color=C["text"]), unit="км/ч"),
                _metric("Макс.", ft.Text(f"{mx:.1f}", size=20, weight=ft.FontWeight.BOLD, color=C["text"]), unit="км/ч"),
            ],
        )

        self.detail_container.content = ft.Column(
            [
                ft.Row(
                    [
                        ft.IconButton(ft.Icons.ARROW_BACK, tooltip="Назад", on_click=self._close_detail),
                        ft.Text(ride.name, size=16, weight=ft.FontWeight.BOLD, color=C["text"], expand=True),
                        ft.IconButton(ft.Icons.DELETE_OUTLINE, tooltip="Удалить", on_click=lambda e, rid=ride_id: self._delete_ride(rid)),
                    ]
                ),
                info_row,
                ft.Text(f"Набор высоты: +{asc:.0f} м", size=13, color=C["muted"]),
                self._detail_map_img,
                self._detail_speed_img,
                self._detail_ele_img,
                self._detail_power_img,
            ],
            spacing=10,
            scroll=ft.ScrollMode.AUTO,
        )
        self.list_container.visible = False
        self.detail_container.visible = True
        self.page.update()
        self.page.run_task(self._render_detail, ride)

    async def _render_detail(self, ride) -> None:
        try:
            speed_p = self._chart_path("detail_speed")
            ele_p = self._chart_path("detail_ele")
            power_p = self._chart_path("detail_power")
            map_p = self._chart_path("detail_map")
            record_m = self._record_km * 1000.0 if self._record_km > 0 else None
            await asyncio.to_thread(render_speed_chart, ride, speed_p, record_m)
            await asyncio.to_thread(render_elevation_chart, ride, ele_p, record_m)
            await asyncio.to_thread(render_power_chart, ride, power_p)
            await asyncio.to_thread(render_ride_map, ride, map_p)
        except Exception as ex:
            self._log_error("detail", str(ex))
        self._detail_speed_img.src = str(speed_p)
        self._detail_speed_img.visible = True
        self._detail_ele_img.src = str(ele_p)
        self._detail_ele_img.visible = True
        self._detail_power_img.src = str(power_p)
        self._detail_power_img.visible = True
        self._detail_map_img.src = str(map_p)
        self._detail_map_img.visible = True
        self.page.update()
        self.page.run_task(self._label_ride_map, ride, "detail_map", self._detail_map_img)

    def _close_detail(self, e) -> None:
        self.detail_container.visible = False
        self.list_container.visible = True
        self._refresh_history()

    def _delete_ride(self, ride_id: int) -> None:
        db.RideDatabase.delete_ride(ride_id)
        self._ghost_rides = [g for g in self._ghost_rides if g["id"] != ride_id]
        if not self._ghost_rides:
            self.ghost_switch.value = False
        self._refresh_ghost_chips()
        self._close_detail(None)
        self._refresh_ghost_options()

    async def _on_clear_all(self, e) -> None:
        db.RideDatabase.clear_all()
        self._ghost_rides = []
        self.ghost_switch.value = False
        self._refresh_ghost_chips()
        self._refresh_history()
        self._refresh_ghost_options()
        self._snack("История очищена")

    async def _on_import(self, e) -> None:
        files = await self.picker.pick_files(
            dialog_title="Выбрать GPX",
            allowed_extensions=["gpx"],
            allow_multiple=False,
        )
        if not files:
            return
        f = files[0]
        try:
            if f.path:
                ride = parse_gpx(f.path)
            elif f.bytes:
                tmp = self.data_dir / "import.gpx"
                tmp.write_bytes(f.bytes)
                ride = parse_gpx(tmp)
            else:
                raise ValueError("Файл недоступен")
            db.RideDatabase.add_ride(ride)
            self._snack(f"Импортировано: {ride.name}")
            self._refresh_history()
            self._refresh_ghost_options()
        except Exception as ex:
            self._snack(f"Ошибка импорта: {ex}")

    # ------------------------------------------------------------ stats tab

    def _build_stats_tab(self) -> ft.Container:
        self.stats_rides_txt = ft.Text("0", size=22, weight=ft.FontWeight.BOLD, color=C["text"])
        self.stats_km_txt = ft.Text("0.0", size=22, weight=ft.FontWeight.BOLD, color=C["text"])
        self.stats_time_txt = ft.Text("0:00", size=22, weight=ft.FontWeight.BOLD, color=C["text"])
        self.stats_asc_txt = ft.Text("0", size=22, weight=ft.FontWeight.BOLD, color=C["text"])

        cards_row = ft.Row(
            spacing=6,
            controls=[
                _metric("Поездок", self.stats_rides_txt),
                _metric("Всего, км", self.stats_km_txt),
                _metric("Время", self.stats_time_txt),
                _metric("Набор, м", self.stats_asc_txt),
            ],
        )
        self.stats_dist_img = ft.Image(src="", visible=False)
        self.stats_speed_img = ft.Image(src="", visible=False)
        return ft.Container(
            expand=True,
            visible=False,
            padding=8,
            content=ft.Column(
                [
                    ft.Text("Графики и статистика", size=18, weight=ft.FontWeight.BOLD, color=C["text"]),
                    cards_row,
                    self.stats_dist_img,
                    self.stats_speed_img,
                ],
                spacing=12,
                scroll=ft.ScrollMode.AUTO,
            ),
        )

    async def _refresh_stats(self) -> None:
        try:
            metas = db.RideDatabase.list_rides()
            total_km = sum((m["distance_m"] or 0.0) for m in metas) / 1000.0
            total_s = sum(m["duration_s"] or 0.0 for m in metas)
            total_asc = sum(m["elevation_gain_m"] or 0.0 for m in metas)
            self.stats_rides_txt.value = str(len(metas))
            self.stats_km_txt.value = f"{total_km:.1f}"
            self.stats_time_txt.value = fmt_dur(total_s)
            self.stats_time_txt.size = 17 if str(self.stats_time_txt.value).count(":") >= 2 else 22
            self.stats_asc_txt.value = f"{total_asc:.0f}"
            dist_p = self._chart_path("stats_dist")
            speed_p = self._chart_path("stats_speed")
            await asyncio.to_thread(render_rides_distance, metas, dist_p)
            await asyncio.to_thread(render_rides_speed, metas, speed_p)
            self.stats_dist_img.src = str(dist_p)
            self.stats_dist_img.visible = True
            self.stats_speed_img.src = str(speed_p)
            self.stats_speed_img.visible = True
        except Exception as ex:
            self._log_error("stats", str(ex))
        self.page.update()

    # ------------------------------------------------------------ map tab

    def _build_map_tab(self) -> ft.Container:
        self.map_img = ft.Image(src="", visible=False)
        self.map_note = ft.Text("Нажмите «Обновить»", size=12, color=C["muted"])
        return ft.Container(
            expand=True,
            visible=False,
            padding=8,
            content=ft.Column(
                [
                    ft.Row(
                        [
                            ft.Text("Тепловая карта", size=18, weight=ft.FontWeight.BOLD, color=C["text"], expand=True),
                            ft.FilledButton(
                                "Обновить",
                                icon=ft.Icons.REFRESH,
                                on_click=lambda e: self.page.run_task(self._refresh_map),
                            ),
                            ft.IconButton(
                                ft.Icons.FILE_DOWNLOAD,
                                tooltip="Экспорт HTML",
                                on_click=self._on_export,
                            ),
                        ]
                    ),
                    self.map_img,
                    ft.Row([self.map_note], alignment=ft.MainAxisAlignment.CENTER),
                ],
                spacing=10,
                scroll=ft.ScrollMode.AUTO,
            ),
        )

    async def _refresh_map(self) -> None:
        try:
            self.map_note.value = "Строю карту..."
            self.page.update()
            out_path = self._chart_path("heatmap")
            rides, path = await asyncio.to_thread(
                mr.build_preview, out_path, (900, 700), 200, C
            )
            self.map_img.src = str(path)
            self.map_img.visible = True
            self.map_note.value = f"Поездок на карте: {rides}"
            self.page.run_task(self._label_heatmap)
        except Exception as ex:
            self._log_error("map", str(ex))
        self.page.update()

    async def _label_heatmap(self) -> None:
        """Перерисовать тепловую карту с городами и районами (как в картах)."""
        try:
            bounds = await asyncio.to_thread(mr.rides_bounds)
            if not bounds:
                return
            lat0, lat1, lon0, lon1 = bounds
            places = await self._places_for_ride(
                [(lat0, lon0), (lat1, lon1)]
            )
            if not places:
                return
            out = self._chart_path("heatmap")
            _, path = await asyncio.to_thread(
                mr.build_preview, out, (900, 700), 200, C, places
            )
            self.map_img.src = str(path)
            self.map_img.visible = True
            self.page.update()
        except Exception as ex:
            self._log_quiet("map_labels", str(ex))

    async def _on_export(self, e) -> None:
        path = await self.picker.save_file(
            dialog_title="Сохранить тепловую карту",
            file_name="heatmap.html",
            allowed_extensions=["html"],
        )
        if not path:
            return
        try:
            html_out, _ = await asyncio.to_thread(
                hb.build_heatmap, cfg.HEATMAP_PATH, True
            )
            shutil.copy2(html_out, path)
            self._snack("Тепловая карта сохранена")
        except Exception as ex:
            self._snack(f"Ошибка: {ex}")

    # ------------------------------------------------------------- common

    def _on_tab(self, e) -> None:
        idx = int(e.control.selected_index)
        for i, tab in enumerate(self.tabs):
            tab.visible = i == idx
        if idx == 1:
            self._refresh_history()
        elif idx == 2:
            self.page.run_task(self._refresh_stats)
        elif idx == 3:
            self.page.run_task(self._refresh_map)
        self.page.update()

    def _snack(self, msg: str) -> None:
        self.page.show_dialog(
            ft.SnackBar(
                content=ft.Text(msg, color=C["text"]),
                bgcolor=C["card"],
                duration=3000,
            )
        )

    def _log_error(self, ctx: str, msg: str) -> None:
        """Записать ошибку в error.log и показать её в снакбаре."""
        line = f"[{datetime.now():%H:%M:%S}] {ctx}: {msg}\n"
        try:
            with open(self.data_dir / "error.log", "a", encoding="utf-8") as f:
                f.write(line)
        except Exception:
            pass
        try:
            self._snack(f"{ctx}: {msg[:140]}")
        except Exception:
            pass

    def _log_quiet(self, ctx: str, msg: str) -> None:
        """Записать в error.log без всплывающего сообщения (сеть/подписи)."""
        try:
            with open(self.data_dir / "error.log", "a", encoding="utf-8") as f:
                f.write(f"[{datetime.now():%H:%M:%S}] {ctx}: {msg}\n")
        except Exception:
            pass

    def _on_error(self, e) -> None:
        self._log_error("app", str(getattr(e, "data", e))[:4000])


async def main(page: ft.Page) -> None:
    support = await StoragePaths().get_application_support_directory()
    data_dir = Path(support) / "ridefolio"
    legacy_dir = Path(support) / "treker"
    if not data_dir.exists() and legacy_dir.exists():
        try:
            legacy_dir.rename(data_dir)
        except OSError:
            pass
    data_dir.mkdir(parents=True, exist_ok=True)

    cfg.DATA_DIR = data_dir
    cfg.DB_PATH = data_dir / "rides.db"
    cfg.HEATMAP_PATH = data_dir / "heatmap.html"
    db.DB_PATH = cfg.DB_PATH
    mr.DATA_DIR = data_dir
    mr.MAP_PREVIEW_PATH = data_dir / "map_preview.png"
    hb.HEATMAP_PATH = cfg.HEATMAP_PATH

    db.RideDatabase.init()

    app = RidefolioApp(page, data_dir)
    await app.setup()


def start() -> None:
    ft.run(main, view=ft.AppView.FLET_APP)


if __name__ == "__main__":
    start()
