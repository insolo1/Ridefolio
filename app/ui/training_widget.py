from __future__ import annotations

from datetime import datetime

from PyQt5.QtCore import QElapsedTimer, Qt, QTimer, pyqtSignal
from PyQt5.QtGui import QFont
from PyQt5.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from app.core.config import COLORS, FONT_FAMILY
from app.core.database import RideDatabase
from app.core.ride import Ride, RidePoint
from app.core.simulator import RideSimulator, SimState
from app.ui.progress_ring import ProgressRing

from mobile.engine import (
    AERO_AREA_M2,
    AERO_CD,
    AIR_DENSITY_KG_M3,
    GRAVITY_M_S2,
    HUMAN_EFFICIENCY,
    ROLL_COEFF,
)

STATE_IDLE = "idle"
STATE_RUNNING = "running"
STATE_PAUSED = "paused"

STATUS_STYLE = {
    STATE_IDLE: f"color: {COLORS['muted']};",
    STATE_RUNNING: f"color: {COLORS['green']};",
    STATE_PAUSED: f"color: {COLORS['yellow']};",
}


def _font(size: int, bold: bool = False) -> QFont:
    font = QFont(FONT_FAMILY, size)
    font.setBold(bold)
    return font


def format_hms(seconds: float) -> str:
    s = int(max(0.0, round(seconds)))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h}:{m:02d}:{sec:02d}"


class TrainingWidget(QWidget):
    ride_finished = pyqtSignal(object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("page")
        self._state = STATE_IDLE
        self._sim = RideSimulator(target_km=50.0)
        self._points: list[RidePoint] = []
        self._elapsed_s = 0.0
        self._wall = QElapsedTimer()
        self._last_wall_ms = 0
        self._last_sample_s = 0.0
        self._elev_gain = 0.0
        self._last_ele = self._sim.elevation_at(0.0)
        self._last_dist = 0.0
        self._energy_j = 0.0
        self._ghost: dict | None = None
        self._tick = QTimer(self)
        self._tick.setInterval(100)
        self._tick.timeout.connect(self._on_tick)
        self._build_ui()
        self.refresh_ghosts()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(14)

        root.addWidget(self._build_controls())
        root.addWidget(self._build_settings())

        mid = QHBoxLayout()
        mid.setSpacing(14)
        mid.addWidget(self._build_left_panel(), 1)
        mid.addWidget(self._build_center(), 2)
        mid.addWidget(self._build_right_panel(), 1)
        root.addLayout(mid, 1)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 1000)
        self.progress_bar.setValue(0)
        root.addWidget(self.progress_bar)

    def _build_controls(self) -> QFrame:
        card = QFrame()
        card.setObjectName("card")
        lay = QHBoxLayout(card)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(14)

        left = QVBoxLayout()
        left.setSpacing(4)
        cap = QLabel("Целевая дистанция")
        cap.setFont(_font(11))
        cap.setStyleSheet(f"color: {COLORS['muted']};")
        self.spin = QDoubleSpinBox()
        self.spin.setRange(0.1, 999.0)
        self.spin.setDecimals(1)
        self.spin.setValue(50.0)
        self.spin.setSuffix(" км")
        self.spin.setSingleStep(5.0)
        self.spin.setFont(_font(13))
        self.spin.setFixedWidth(170)
        left.addWidget(cap)
        left.addWidget(self.spin)
        lay.addLayout(left)

        status_box = QVBoxLayout()
        status_box.setSpacing(4)
        status_cap = QLabel("Статус")
        status_cap.setFont(_font(11))
        status_cap.setStyleSheet(f"color: {COLORS['muted']};")
        self.l_status = QLabel("Готов к старту")
        self.l_status.setFont(_font(13, True))
        self.l_status.setStyleSheet(STATUS_STYLE[STATE_IDLE])
        status_box.addWidget(status_cap)
        status_box.addWidget(self.l_status)
        lay.addLayout(status_box)

        lay.addStretch(1)

        self.btn_start = QPushButton("Старт тренировки")
        self.btn_start.setObjectName("primary")
        self.btn_start.setFixedHeight(44)
        self.btn_start.setMinimumWidth(190)
        self.btn_start.clicked.connect(self.start)
        lay.addWidget(self.btn_start)

        self.btn_pause = QPushButton("Пауза")
        self.btn_pause.setFixedHeight(44)
        self.btn_pause.setMinimumWidth(110)
        self.btn_pause.setEnabled(False)
        self.btn_pause.clicked.connect(self.toggle_pause)
        lay.addWidget(self.btn_pause)

        self.btn_finish = QPushButton("Завершить и сохранить")
        self.btn_finish.setFixedHeight(44)
        self.btn_finish.setMinimumWidth(170)
        self.btn_finish.setEnabled(False)
        self.btn_finish.clicked.connect(self.finish)
        lay.addWidget(self.btn_finish)

        self.btn_reset = QPushButton("Сброс")
        self.btn_reset.setFixedHeight(44)
        self.btn_reset.setMinimumWidth(90)
        self.btn_reset.setEnabled(False)
        self.btn_reset.clicked.connect(self.reset)
        lay.addWidget(self.btn_reset)

        return card

    def _build_settings(self) -> QFrame:
        card = QFrame()
        card.setObjectName("card")
        lay = QHBoxLayout(card)
        lay.setContentsMargins(16, 10, 16, 10)
        lay.setSpacing(18)

        self.sim_check = QCheckBox("Симуляция движения (без GPS)")
        self.sim_check.setChecked(False)
        self.sim_check.setFont(_font(12))
        self.sim_check.setToolTip(
            "Демо-режим для ПК: виртуальная скорость и маршрут вокруг дома. "
            "Без галочки тренировка не «едет» — идёт только таймер."
        )
        lay.addWidget(self.sim_check)

        self.ghost_check = QCheckBox("Призрак")
        self.ghost_check.setFont(_font(12))
        self.ghost_check.setToolTip(
            "Сравнение с прошлой поездкой: где вы были бы относительно неё"
        )
        self.ghost_check.stateChanged.connect(self._on_ghost_toggle)
        lay.addWidget(self.ghost_check)

        self.ghost_combo = QComboBox()
        self.ghost_combo.setMinimumWidth(230)
        self.ghost_combo.setToolTip("Поездка-соперник из истории")
        self.ghost_combo.currentIndexChanged.connect(self._on_ghost_toggle)
        lay.addWidget(self.ghost_combo)

        self.rider_spin = QDoubleSpinBox()
        self.rider_spin.setRange(20.0, 250.0)
        self.rider_spin.setValue(77.0)
        self.rider_spin.setSuffix(" кг")
        self.rider_spin.setFixedWidth(110)
        self.rider_spin.setToolTip("Вес райдера — для оценки мощности и калорий")
        lay.addWidget(self._input_box("Райдер", self.rider_spin))

        self.bike_spin = QDoubleSpinBox()
        self.bike_spin.setRange(3.0, 40.0)
        self.bike_spin.setValue(13.0)
        self.bike_spin.setSuffix(" кг")
        self.bike_spin.setFixedWidth(110)
        self.bike_spin.setToolTip("Вес велосипеда — для оценки мощности")
        lay.addWidget(self._input_box("Велосипед", self.bike_spin))

        lay.addStretch(1)
        return card

    def _input_box(self, caption: str, widget: QWidget) -> QFrame:
        box = QFrame()
        box.setStyleSheet("background: transparent; border: none;")
        lay = QVBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)
        cap = QLabel(caption)
        cap.setFont(_font(10))
        cap.setStyleSheet(f"color: {COLORS['muted']};")
        lay.addWidget(cap)
        lay.addWidget(widget)
        return box

    def _build_left_panel(self) -> QFrame:
        card = QFrame()
        card.setObjectName("card")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(16)

        cap = QLabel("ТЕКУЩАЯ СКОРОСТЬ")
        cap.setFont(_font(11))
        cap.setStyleSheet(f"color: {COLORS['muted']};")
        lay.addWidget(cap)

        self.l_speed = QLabel("0.0")
        self.l_speed.setFont(_font(48, True))
        self.l_speed.setStyleSheet(f"color: {COLORS['accent']};")
        lay.addWidget(self.l_speed)

        unit = QLabel("км/ч")
        unit.setFont(_font(14))
        unit.setStyleSheet(f"color: {COLORS['muted']};")
        lay.addWidget(unit)

        lay.addStretch(1)

        lay.addWidget(self._metric("Таймер", f"color: {COLORS['text']};", 26))
        self.l_timer = self._last_metric
        lay.addWidget(self._metric("Средняя скорость, км/ч", f"color: {COLORS['text']};", 18))
        self.l_avg = self._last_metric
        lay.addWidget(self._metric("Набор высоты, м", f"color: {COLORS['green']};", 18))
        self.l_gain = self._last_metric
        lay.addWidget(self._metric("Осталось до цели, км", f"color: {COLORS['yellow']};", 18))
        self.l_left = self._last_metric
        lay.addWidget(self._metric("Призрак", f"color: {COLORS['blue']};", 18))
        self.l_ghost = self._last_metric

        return card

    def _build_center(self) -> QFrame:
        card = QFrame()
        card.setObjectName("card")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(16, 12, 16, 16)
        lay.setSpacing(6)

        self.ring = ProgressRing()
        self.ring.set_labels("Цель тренировки", "50,0 км")
        lay.addWidget(self.ring, 0, Qt.AlignHCenter)

        hint = QLabel(
            "Галочка «Симуляция движения» — виртуальная езда без GPS. "
            "Без неё идёт только таймер"
        )
        hint.setFont(_font(11))
        hint.setStyleSheet(f"color: {COLORS['muted']};")
        hint.setAlignment(Qt.AlignCenter)
        lay.addWidget(hint)
        return card

    def _build_right_panel(self) -> QFrame:
        card = QFrame()
        card.setObjectName("card")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(16)

        cap = QLabel("ПРОЙДЕНО")
        cap.setFont(_font(11))
        cap.setStyleSheet(f"color: {COLORS['muted']};")
        lay.addWidget(cap)

        self.l_dist = QLabel("0.00")
        self.l_dist.setFont(_font(38, True))
        self.l_dist.setStyleSheet(f"color: {COLORS['blue']};")
        lay.addWidget(self.l_dist)

        self.l_dist_km = QLabel("из 50,0 км")
        self.l_dist_km.setFont(_font(14))
        self.l_dist_km.setStyleSheet(f"color: {COLORS['muted']};")
        lay.addWidget(self.l_dist_km)

        lay.addStretch(1)

        lay.addWidget(self._metric("Темп, мин/км", f"color: {COLORS['text']};", 18))
        self.l_pace = self._last_metric
        lay.addWidget(self._metric("Время в движении", f"color: {COLORS['text']};", 18))
        self.l_moving = self._last_metric
        lay.addWidget(self._metric("Мощность, Вт", f"color: {COLORS['accent']};", 18))
        self.l_power = self._last_metric
        lay.addWidget(self._metric("Калории, ккал", f"color: {COLORS['text']};", 18))
        self.l_kcal = self._last_metric

        return card

    def _metric(self, caption: str, color_style: str, size: int) -> QFrame:
        box = QFrame()
        box.setStyleSheet("background: transparent; border: none;")
        lay = QVBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)
        cap = QLabel(caption)
        cap.setFont(_font(10))
        cap.setStyleSheet(f"color: {COLORS['muted']};")
        lay.addWidget(cap)
        value = QLabel("—")
        value.setFont(_font(size, True))
        value.setStyleSheet(color_style)
        lay.addWidget(value)
        self._last_metric = value
        return box

    def _set_status(self, state: str, text: str) -> None:
        self.l_status.setText(text)
        self.l_status.setStyleSheet(STATUS_STYLE[state])

    # ------------------------------------------------- inputs: sim, ghost

    def refresh_ghosts(self) -> None:
        """Rebuild the ghost ride picker from the ride history."""
        current = self.ghost_combo.currentData()
        self.ghost_combo.blockSignals(True)
        self.ghost_combo.clear()
        self.ghost_combo.addItem("Поездка для сравнения…", None)
        for meta in RideDatabase.list_rides():
            dist = (meta["distance_m"] or 0.0) / 1000.0
            self.ghost_combo.addItem(
                f"#{meta['id']} · {dist:.1f} км · {(meta['started_at'] or '')[:10]}",
                meta["id"],
            )
        if current is not None:
            idx = self.ghost_combo.findData(current)
            if idx >= 0:
                self.ghost_combo.setCurrentIndex(idx)
        self.ghost_combo.blockSignals(False)
        self._on_ghost_toggle()

    def _on_ghost_toggle(self, *args) -> None:
        if not self.ghost_check.isChecked():
            self._ghost = None
            self.l_ghost.setText("—")
            return
        ride_id = self.ghost_combo.currentData()
        if not ride_id:
            self._ghost = None
            self.l_ghost.setText("нет поездок")
            return
        ride = RideDatabase.load_ride(int(ride_id))
        dists: list[float] = []
        times: list[float] = []
        prev = None
        if ride is not None:
            for p in ride.points:
                if p.dist is None or p.sec is None:
                    continue
                if prev is not None and p.dist - prev < 5.0:
                    continue
                dists.append(p.dist)
                times.append(float(p.sec))
                prev = p.dist
        if len(dists) >= 2:
            self._ghost = {"name": ride.name, "dists": dists, "times": times}
            self.l_ghost.setText("0:00")
        else:
            self._ghost = None
            self.l_ghost.setText("мало данных")

    def _ghost_time_at(self, dist_m: float) -> float | None:
        ghost = self._ghost
        if not ghost or not ghost["dists"]:
            return None
        import bisect

        dists, times = ghost["dists"], ghost["times"]
        if dist_m <= dists[0]:
            return times[0]
        if dist_m >= dists[-1]:
            return times[-1]
        i = bisect.bisect_left(dists, dist_m)
        if i <= 0:
            return times[0]
        d0, d1 = dists[i - 1], dists[i]
        if d1 - d0 < 1e-6:
            return times[i]
        frac = (dist_m - d0) / (d1 - d0)
        return times[i - 1] + frac * (times[i] - times[i - 1])

    # ------------------------------------------------- estimated power

    def _power_w(self, speed_kph: float, grade: float) -> float:
        v = speed_kph / 3.6
        if v < 0.5:
            return 0.0
        mass = self.rider_spin.value() + self.bike_spin.value()
        p = (
            ROLL_COEFF * mass * GRAVITY_M_S2 * v
            + 0.5 * AIR_DENSITY_KG_M3 * AERO_CD * AERO_AREA_M2 * v ** 3
            + mass * GRAVITY_M_S2 * v * grade
        )
        return max(0.0, p)

    def _idle_state(self) -> SimState:
        """Состояние без движения (симуляция выключена)."""
        return SimState(
            speed_kph=0.0,
            distance_m=self._sim.distance_m,
            elevation_m=self._sim.elevation_at(self._sim.loop_offset()),
            finished=False,
        )

    def start(self) -> None:
        if self._state != STATE_IDLE:
            return
        target_km = self.spin.value()
        self._sim = RideSimulator(target_km=target_km)
        self._points = []
        self._elapsed_s = 0.0
        self._elev_gain = 0.0
        self._last_ele = self._sim.elevation_at(0.0)
        self._last_dist = 0.0
        self._energy_j = 0.0
        self._last_sample_s = 0.0
        self.refresh_ghosts()
        self._wall.start()
        self._last_wall_ms = 0
        self.ring.set_labels("Цель тренировки", f"{target_km:.1f} км")
        self.l_dist_km.setText(f"из {target_km:.1f} км")
        self._state = STATE_RUNNING
        self._tick.start()
        self.spin.setEnabled(False)
        self.btn_start.setEnabled(False)
        self.btn_pause.setEnabled(True)
        self.btn_pause.setText("Пауза")
        self.btn_finish.setEnabled(True)
        self.btn_reset.setEnabled(True)
        self._set_status(
            STATE_RUNNING,
            "Тренировка идёт" if self.simulate
            else "Тренировка идёт · симуляция выключена (нет GPS)",
        )
        self._update_display()

    def toggle_pause(self) -> None:
        if self._state == STATE_RUNNING:
            self._state = STATE_PAUSED
            self._tick.stop()
            self.btn_pause.setText("Продолжить")
            self._set_status(STATE_PAUSED, "Пауза")
        elif self._state == STATE_PAUSED:
            self._state = STATE_RUNNING
            self._last_wall_ms = self._wall.elapsed()
            self._tick.start()
            self.btn_pause.setText("Пауза")
            self._set_status(STATE_RUNNING, "Тренировка идёт")

    def finish(self) -> None:
        if self._state not in (STATE_RUNNING, STATE_PAUSED):
            return
        self._tick.stop()
        self._state = STATE_IDLE
        state = self._idle_state()
        self._append_sample(state)
        ride = self._build_ride()
        RideDatabase.add_ride(ride) if ride.points else None
        self._set_idle_controls()
        self.ring.set_percent(self._current_percent())
        self.l_status.setText("Тренировка завершена")
        self.l_status.setStyleSheet(f"color: {COLORS['green']};")
        QApplication.beep()
        if ride.points:
            self.ride_finished.emit(ride)

    def reset(self) -> None:
        self._tick.stop()
        self._state = STATE_IDLE
        self._sim = RideSimulator(target_km=self.spin.value())
        self._points = []
        self._elapsed_s = 0.0
        self._elev_gain = 0.0
        self._last_ele = self._sim.elevation_at(0.0)
        self._last_dist = 0.0
        self._energy_j = 0.0
        self._set_idle_controls()
        self.l_speed.setText("0.0")
        self.l_dist.setText("0.00")
        self.l_timer.setText("0:00:00")
        self.l_avg.setText("—")
        self.l_gain.setText("0")
        self.l_left.setText("—")
        self.l_pace.setText("—")
        self.l_moving.setText("0:00:00")
        self.l_power.setText("—")
        self.l_kcal.setText("0")
        self._on_ghost_toggle()
        self.ring.set_percent(0)
        self.ring.set_labels("Цель тренировки", f"{self.spin.value():.1f} км")
        self.progress_bar.setValue(0)
        self.l_dist_km.setText(f"из {self.spin.value():.1f} км")
        self._set_status(STATE_IDLE, "Готов к старту")

    @property
    def simulate(self) -> bool:
        """Движение включается только галочкой (по умолчанию выключено)."""
        return self.sim_check.isChecked()

    def _set_idle_controls(self) -> None:
        self.spin.setEnabled(True)
        self.btn_start.setEnabled(True)
        self.btn_pause.setEnabled(False)
        self.btn_pause.setText("Пауза")
        self.btn_finish.setEnabled(False)
        self.btn_reset.setEnabled(False)

    def _current_percent(self) -> float:
        return min(100.0, self._sim.distance_m / self._sim.target_m * 100.0)

    def _append_sample(self, state) -> None:
        if self._elapsed_s - self._last_sample_s >= 1.0 or not self._points:
            lat, lon = self._sim.project(self._sim.distance_m)
            self._points.append(
                RidePoint(
                    sec=self._elapsed_s,
                    lat=lat,
                    lon=lon,
                    ele=state.elevation_m,
                    speed=state.speed_kph,
                    dist=self._sim.distance_m,
                )
            )
            self._last_sample_s = self._elapsed_s

    def _build_ride(self) -> Ride:
        ride = Ride(
            name=f"Тренировка {datetime.now():%d.%m.%Y %H:%M}",
            source="manual",
            started_at=datetime.now(),
            points=self._points,
        )
        return ride

    def _on_tick(self) -> None:
        if self._state != STATE_RUNNING:
            return
        now = self._wall.elapsed()
        dt = (now - self._last_wall_ms) / 1000.0
        self._last_wall_ms = now
        if dt <= 0:
            return
        if self.simulate:
            state = self._sim.step(dt)
        else:
            state = self._idle_state()
        self._elapsed_s += dt
        prev_ele = self._last_ele
        if state.elevation_m > prev_ele:
            self._elev_gain += state.elevation_m - prev_ele
        step_m = state.distance_m - self._last_dist
        grade = (state.elevation_m - prev_ele) / step_m if step_m > 1.0 else 0.0
        self._last_ele = state.elevation_m
        self._last_dist = state.distance_m
        power = self._power_w(state.speed_kph, grade)
        self._energy_j += power * dt
        self._power = power

        self._append_sample(state)
        self._update_display(state)
        if state.finished:
            self.finish()

    def _update_display(self, state=None) -> None:
        if state is None:
            state = self._idle_state()
        dist_m = state.distance_m
        percent = self._current_percent()
        self.l_speed.setText(f"{state.speed_kph:.1f}")
        self.l_dist.setText(f"{dist_m / 1000.0:.2f}")
        self.l_timer.setText(format_hms(self._elapsed_s))
        self.l_moving.setText(format_hms(self._elapsed_s))
        avg = (dist_m / self._elapsed_s * 3.6) if self._elapsed_s > 1.0 else 0.0
        self.l_avg.setText(f"{avg:.1f}")
        self.l_gain.setText(f"{self._elev_gain:.0f}")
        left_km = max(0.0, self._sim.target_m - dist_m) / 1000.0
        self.l_left.setText(f"{left_km:.2f}")
        pace = (self._elapsed_s / 60.0) / (dist_m / 1000.0) if dist_m > 10 else 0.0
        self.l_pace.setText(f"{pace:.2f}" if pace > 0 else "—")
        power = getattr(self, "_power", 0.0)
        self.l_power.setText(f"{power:.0f}" if power > 0 else "—")
        self.l_kcal.setText(f"{int(self._energy_j / 4184.0 / HUMAN_EFFICIENCY)}")
        if self._ghost and dist_m > 50.0:
            ghost_t = self._ghost_time_at(dist_m)
            if ghost_t is not None:
                delta = self._elapsed_s - ghost_t
                if abs(delta) < 1.0:
                    self.l_ghost.setText("ровно")
                elif delta < 0:
                    self.l_ghost.setText(f"впереди {format_hms(-delta)}")
                else:
                    self.l_ghost.setText(f"отстаём {format_hms(delta)}")
        self.ring.set_percent(percent)
        self.progress_bar.setValue(int(percent * 10))