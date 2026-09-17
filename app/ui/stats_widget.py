from __future__ import annotations

import matplotlib

matplotlib.use("Qt5Agg")

import numpy as np
from matplotlib.backends.backend_qt5agg import FigureCanvasQTAgg as FigureCanvas
from matplotlib.collections import LineCollection, PolyCollection
from matplotlib.colors import Normalize, TwoSlopeNorm
from matplotlib.figure import Figure

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QFont
from PyQt5.QtWidgets import QFrame, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from app.core.analytics import build_series, format_duration, summarize
from app.core.config import COLORS, FONT_FAMILY
from app.core.ride import Ride

CHART_MAX_POINTS = 4000


class StatsWidget(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("page")
        self._current: Ride | None = None
        self._canvas = None
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(14)

        header = QFrame()
        header.setObjectName("card")
        lay = QHBoxLayout(header)
        lay.setContentsMargins(16, 12, 16, 12)

        title = QLabel("Аналитика поездки")
        title.setFont(QFont(FONT_FAMILY, 16, QFont.Bold))
        lay.addWidget(title)

        self.l_ride_name = QLabel("Пока нет данных — загрузите GPX или завершите тренировку")
        self.l_ride_name.setFont(QFont(FONT_FAMILY, 11))
        self.l_ride_name.setStyleSheet(f"color: {COLORS['muted']};")
        lay.addWidget(self.l_ride_name)
        lay.addStretch(1)
        root.addWidget(header)

        self.cards_row = QHBoxLayout()
        self.cards_row.setSpacing(12)
        self._card_frames: list[QLabel] = []
        self._card_frames.append(self._card("Дистанция, км")[1])
        self._card_frames.append(self._card("Время в пути")[1])
        self._card_frames.append(self._card("Средняя скорость, км/ч")[1])
        self._card_frames.append(self._card("Макс. скорость, км/ч")[1])
        self._card_frames.append(self._card("Набор высоты, м")[1])
        root.addLayout(self.cards_row)

        self.chart_holder = QWidget()
        self.chart_lay = QVBoxLayout(self.chart_holder)
        self.chart_lay.setContentsMargins(0, 0, 0, 0)
        root.addWidget(self.chart_holder, 1)

    def _card(self, caption: str) -> tuple[QFrame, QLabel]:
        frame = QFrame()
        frame.setObjectName("statCard")
        lay = QVBoxLayout(frame)
        lay.setContentsMargins(14, 10, 14, 10)
        lay.setSpacing(4)
        cap = QLabel(caption)
        cap.setFont(QFont(FONT_FAMILY, 10))
        cap.setStyleSheet(f"color: {COLORS['muted']};")
        lay.addWidget(cap)
        value = QLabel("—")
        value.setFont(QFont(FONT_FAMILY, 20, QFont.Bold))
        value.setStyleSheet(f"color: {COLORS['text']};")
        lay.addWidget(value)
        self.cards_row.addWidget(frame, 1)
        return frame, value

    def _cards(self) -> list[QLabel]:
        return self._card_frames

    def show_ride(self, ride: Ride) -> None:
        self._current = ride
        self.l_ride_name.setText(
            f"{ride.name} · точек: {len(ride.points)}"
            + (f" · источник: GPX" if ride.source == "gpx" else " · симуляция")
        )
        summary = summarize(ride)
        km = summary["distance_m"] / 1000.0
        self._cards()[0].setText(f"{km:.2f}")
        self._cards()[1].setText(format_duration(summary["duration_s"]))
        self._cards()[2].setText(f"{summary['avg_speed_kph']:.1f}")
        self._cards()[3].setText(f"{summary['max_speed_kph']:.1f}")
        self._cards()[4].setText(f"{summary['elevation_gain_m']:.0f}")
        self._draw(ride)

    def _ensure_canvas(self) -> FigureCanvas:
        if self._canvas is None:
            figure = Figure(figsize=(10, 5.4), dpi=105)
            figure.set_facecolor(COLORS["bg"])
            self._canvas = FigureCanvas(figure)
            self._canvas.setFocusPolicy(Qt.NoFocus)
            self.chart_lay.addWidget(self._canvas)
        return self._canvas

    @staticmethod
    def _decimate(*series):
        n = len(series[0])
        if n <= CHART_MAX_POINTS:
            return series
        step = n / CHART_MAX_POINTS
        idx = [int(i * step) for i in range(CHART_MAX_POINTS)]
        if idx[-1] != n - 1:
            idx.append(n - 1)
        return tuple([s[i] for i in idx] for s in series)

    def _draw(self, ride: Ride) -> None:
        dists, speeds, grades = build_series(ride)
        eles = [p.ele for p in ride.points]
        if len(dists) < 2:
            return
        dists, speeds, grades, eles = self._decimate(dists, speeds, grades, eles)
        x = np.asarray(dists) / 1000.0
        y_speed = np.asarray(speeds, dtype=float)
        y_ele = np.asarray(eles, dtype=float)
        g = np.asarray(grades[1:], dtype=float)

        canvas = self._ensure_canvas()
        fig = canvas.figure
        fig.clf()
        ax_speed, ax_ele = fig.subplots(
            2, 1, gridspec_kw={"height_ratios": [1.0, 1.15], "hspace": 0.34}
        )
        self._plot_speed(ax_speed, x, y_speed)
        self._plot_elevation(ax_ele, x, y_ele, g)
        fig.subplots_adjust(left=0.08, right=0.97, top=0.95, bottom=0.09, hspace=0.36, wspace=0.2)
        canvas.draw()

    def _plot_speed(self, ax, x, y) -> None:
        if len(x) < 2:
            ax.text(0.5, 0.5, "Недостаточно данных", ha="center", va="center",
                    transform=ax.transAxes, color=COLORS["muted"])
            return
        ax.fill_between(x, 0.0, y, color="#ff2d55", alpha=0.10, linewidth=0)
        points = np.stack([x, y], axis=-1).reshape(-1, 1, 2)
        segs = np.concatenate([points[:-1], points[1:]], axis=1)
        lc = LineCollection(
            segs,
            cmap="plasma",
            norm=Normalize(vmin=float(y.min()), vmax=float(y.max())),
            linewidth=2.4,
        )
        lc.set_array(y[:-1])
        ax.add_collection(lc)
        pad_x = (x.max() - x.min()) * 0.02 or 0.1
        ax.set_xlim(x.min() - pad_x, x.max() + pad_x)
        ax.set_ylim(0.0, float(y.max()) * 1.06)
        ax.set_xlabel("Дистанция, км")
        ax.set_ylabel("Скорость, км/ч")

    def _plot_elevation(self, ax, x, y, grades) -> None:
        if len(x) < 2:
            ax.text(0.5, 0.5, "Недостаточно данных", ha="center", va="center",
                    transform=ax.transAxes, color=COLORS["muted"])
            return
        segs = []
        for i in range(len(x) - 1):
            segs.append([[x[i], 0.0], [x[i], y[i]], [x[i + 1], y[i + 1]], [x[i + 1], 0.0]])
        gmax = float(np.abs(grades).max()) if len(grades) else 1.0
        norm = TwoSlopeNorm(vmin=-max(gmax, 1.0), vcenter=0.0, vmax=max(gmax, 1.0))
        pc = PolyCollection(segs, cmap="RdYlGn_r", norm=norm, array=grades,
                            edgecolors="none")
        ax.add_collection(pc)
        ax.plot(x, y, color="#e6edf3", linewidth=1.4, zorder=3)
        pad_x = (x.max() - x.min()) * 0.02 or 0.1
        ax.set_xlim(x.min() - pad_x, x.max() + pad_x)
        ax.set_ylim(min(0.0, float(y.min()) - 5.0), float(y.max()) + 6.0)
        ax.set_xlabel("Дистанция, км")
        ax.set_ylabel("Высота, м")